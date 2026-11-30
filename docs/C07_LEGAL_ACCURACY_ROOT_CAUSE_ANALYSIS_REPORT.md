# Báo cáo Root Cause Analysis (RCA) Độ Chính Xác Pháp Lý C07 trên Gold DEV

> **Kết luận điều hành (Executive Summary)**: Kết quả đối soát tái lập chính xác **98/208 (`47.12%`, Macro-F1 `0.2310`) ở Static A** và **94/208 (`45.19%`, Macro-F1 `0.2218`) ở Workload-aware B**. Hai phương án **0% recall trên cả `VIOLATED` (0/9) và `MISSING` (0/9)**, trong khi tỷ lệ dự đoán `UNKNOWN` lên tới **54.81% (A)** và **55.77% (B)**. Nghiên cứu lineage ở cấp từng tiêu chí, kiểm chứng mã nguồn, tái hiện 162/162 gói đầu vào khớp byte với `X02`, giải phẫu trực tiếp lỗi validation (`rc08_rejection_anatomy.json`), và 5 nhóm thí nghiệm đối chứng (`E0`–`E4`) chứng minh hệ thống **không bị nghẽn bởi `Workload-aware orchestration` hay thiếu `context window`**, mà bị chi phối bởi **3 nút thắt gốc**: (1) **54/114 lỗi (47.4%) thuộc `RC08 — Evidence Validation`**, gồm cả lỗi `4B` nhầm `legal_article_id`/`non-Q` vào các trường ID lẫn **bug P0 ở backend không map `external_alias="E1"`** và **dead code khiến `repair_invalid_batches=True` không chạy ở `batch_size=1`**; (2) **26/114 lỗi (22.8%) thuộc `RC04 — Evidence Retrieval`** chọn thiếu hoặc bỏ sót chứng cứ/mâu thuẫn gốc; và (3) **18/114 lỗi (15.8%) thuộc `RC09 — Full-Document Review`**, vừa phát sinh **10 false clearance (`ABSENT -> SATISFIED`)** (chiếm 4/9 `VIOLATED` và 6 `UNKNOWN`), vừa bị **cap 110 tiles chặn tại `110/126` tiles trên `CA360_156`**. Ngoài ra, đã xác minh **2 bug logic P0** ở `SourceFactVerifier` (bỏ qua `gia_ban=CONFLICT`) và `content_verifier.py` (short-circuit `SATISFIED` bỏ qua chỗ trống/mâu thuẫn). Hệ thống **chưa đủ điều kiện** để mở rộng sang benchmark 360 hợp đồng.

---

## 1. Phase 1 — Xác minh Benchmark & Baseline Pins

Toàn bộ artifact của benchmark A/B gần nhất tại `data/private/llm_orchestration/paired-dev/` và database local `legal_checker_benchmark_r14` (truy vấn `SET TRANSACTION READ ONLY`) đã được kiểm tra chéo và tái lập đầy đủ ([`benchmark_verification.json`](../data/private/c07_rca/benchmark_verification.json)):

| Tham số / Pin | Giá trị xác minh |
|---|---|
| **Source commit (`HEAD`)** | `c3aea11689724d4ce34cebd5bda7d74d68fdbc5b` (có phần orchestration ở working tree; `historical_worktree_hash` chưa được lưu khi chạy pilot lịch sử) |
| **Dataset / Gold Master release** | `V750_PDF360_V4R2_20261110` · Gold R14 archive SHA-256 `bef754251299d71deccc8903e3c048fa76619ce2ebe9de96ad98466495530c7c` · Split `DEV` |
| **Gold adjudication status** | `AI_SOURCE_ADJUDICATED`, `human_legal_signoff=false`; các file case Gold trong `matched-gold-r14/gold-view/cases/` khớp byte-for-byte với archive |
| **Knowledge snapshot** | `4ab2d7ea296ea908e25c09fcb6d5f073f1ebe1917678b36390f803b1c725804a` (`V750_KNOWLEDGE_OWNER_APPROVED_20261110`, rule `DRAFT_SOURCE_RULES_20261110`) |
| **Model & Digest** | `qwen3.5:4b-q4_K_M` · `d8b0f5e9760cd1682034f292d7ef72ec46f432149be0df7574bf2d6e92e38c04` · Ollama `0.40.17` · RTX 3070 Ti 8 GiB · KV F16 · Flash Attention · 1 slot |
| **Tokenizer & Options** | SHA-256 `5f9e4d4901a92b997e463c1f46055088b6cca5ca61a6522d1b9f64c4bb81cb42` · `temperature=0`, `seed=42`, `think=False`, `num_thread=4`, `margin=32` |
| **Prompt versions** | `C07_SEMANTIC_V16`, `C07_FULL_DOCUMENT_REVIEW_V7`, `C07_MICRO_NLG_V1`, `C11_PERSONALIZATION_V1` |
| **Context / Output / Batch** | C07 (`semantic`, `full_review`, `micro_nlg`): `32.768` ctx / `4.096` output / `batch=1` / char guard `55.000` / timeout `150s` · C02: `4.096` / `512` (thực tế 0 call LLM vì dùng rule extraction) · C11: `4.096` / `1.024` |
| **Call-budget & Recovery policy** | Per-PDF caps: `c02=2`, `semantic=160`, `full_review=110`, `adverse_recheck=20`, `micro_nlg=20`, `recovery=16`, `c11=16`, `run=344` calls / `5.823.730` tokens / `3.620s` deadline |
| **Cache state** | `observed_prompt_cache_count = 0` ở cả A (`438` requests) và B (`437` requests) |
| **Ba PDF & C01 Intake** | `CA360_056` (`HD360_056.pdf`, SHA `8bff3d8f...`, `moc=2015-03-25`, 14 Gold assessed); `CA360_212` (`HD360_212.pdf`, SHA `71283f06...`, `moc=2020-08-16`, 86 Gold assessed); `CA360_156` (`HD360_156.pdf`, SHA `659b4764...`, `moc=2023-07-23`, 108 Gold assessed). Cả 3 đều `DRAFT_REVIEW`, `document_set_complete=true` |
| **Scorer & Manifests** | [`score_benchmark.py`](../scripts/score_benchmark.py) (SHA `3e631a36966f6f4c7493496d7d3f53fe9a4b5dc6745c4e8de65d9b2230f46b5f`) · Manifests A (`18091e08...`) & B (`267b0675...`) khớp toàn bộ file hash |

### Xác minh toàn bộ metrics & kiểm tra denominator 208
- **Tái lập chính xác 100%**: Chấm lại bằng `score_benchmark.py` khớp tuyệt đối file frozen ở cả 2 nhánh: **A = 98/208 (`47.12%`, Macro-F1 `0.2310`)**, **B = 94/208 (`45.19%`, Macro-F1 `0.2218`)**, **X02 = 438 (A) / 437 (B)** (khớp 100% `trace_id`, `input_sha256`, `model_version`, `input_tokens`, `output_tokens`), **Full-review matrix = 2/3** (`CA360_056` và `CA360_212` hoàn chỉnh; `CA360_156` dừng ở 110/126), **C13 integrity = 3/3** (tất cả `DRAFT/PENDING`, khớp source/knowledge/run hashes).
- **Tính đồng nhất của denominator 208**: Hai nhánh có **cùng 208 khóa `(case_id, requirement_id, requirement_version_id, criterion_id)`** và **cùng 208 nhãn Gold (`GOLD`, `ASSESSED`)**, với **0** `NO_PREDICTION`. Ngoài 208 tiêu chí này, mỗi nhánh có đúng **85** tiêu chí `OUTSIDE_REVIEW_SCOPE` bị loại bởi C01 `DRAFT_REVIEW` (`CA360_056`: 7, `CA360_212`: 39, `CA360_156`: 39) — **không thuộc denominator đánh giá 208**.
- **Giải mã 32/162 gói semantic lệch hash trước đây**: Ở lần kiểm tra đầu, `130/162` gói khớp trực tiếp `input_sha256` và `32/162` gói (`137/171` vs `171/171` trên toàn bộ semantic calls) khớp số ký tự nhưng lệch hash. Kiểm chứng cho thấy nguyên nhân 100% là **PostgreSQL `JSONB` sắp xếp lại thứ tự khóa trong `retrieval[].scores`** khi lưu `prediction.json` (ví dụ `context_anchor_rank` đứng trước `internal_reference_context`). Khi khôi phục đúng thứ tự chèn khóa tại runtime trong `HybridRetrievalService` / `context_chunks` / `add_review_candidates`, **162/162 (100%)** gói semantic trong Gold DEV (và **171/171** trên toàn run) ở cả A và B khớp **byte-for-byte** với `X02.input_sha256`.

---

## 2. Phase 2 — Confusion Matrix và Phân bố Dự đoán

Dữ liệu đầy đủ lưu tại [`confusion_matrix_static.json`](../data/private/c07_rca/confusion_matrix_static.json) và [`confusion_matrix_workload_aware.json`](../data/private/c07_rca/confusion_matrix_workload_aware.json).

### Ma trận tổng hợp (mỗi ô ghi `A / B`, hàng là Gold, cột là Prediction)

| Gold \ Prediction | SATISFIED | VIOLATED | MISSING | UNKNOWN | NO_PREDICTION | Support |
|---|---:|---:|---:|---:|---:|---:|
| **SATISFIED** | **73 / 70** | 0 / 0 | 0 / 0 | 75 / 78 | 0 / 0 | **148** |
| **VIOLATED** | 4 / 4 | **0 / 0** | 0 / 0 | 5 / 5 | 0 / 0 | **9** |
| **MISSING** | 0 / 0 | 0 / 0 | **0 / 0** | 9 / 9 | 0 / 0 | **9** |
| **UNKNOWN** | 17 / 18 | 0 / 0 | 0 / 0 | **25 / 24** | 0 / 0 | **42** |
| **Prediction Total** | **94 / 92** | **0 / 0** | **0 / 0** | **114 / 116** | **0 / 0** | **208** |

### Chỉ số tổng hợp, theo lớp và các lát cắt lỗi trọng yếu

| Chỉ số | A — Static | B — Workload-aware |
|---|---:|---:|
| Accuracy | 98/208 (**47.12%**) | 94/208 (**45.19%**) |
| Macro-F1 / Weighted-F1 | **0.2310** / 0.4940 | **0.2218** / 0.4764 |
| `UNKNOWN` prediction rate | 114/208 (**54.81%**) | 116/208 (**55.77%**) |
| `UNKNOWN` đúng Gold / sai Gold | **25** / **89** | **24** / **92** |
| False `SATISFIED` rate | 21/208 (**10.10%**) | 22/208 (**10.58%**) |
| False `VIOLATED` rate | 0/208 (**0.00%**) | 0/208 (**0.00%**) |
| `MISSING` classification errors / Missing prediction count | 9 / 0 | 9 / 0 |
| `Gold SATISFIED -> Pred UNKNOWN` | 75 | 78 |
| `Gold VIOLATED -> Pred UNKNOWN` | 5 | 5 |
| `Gold MISSING -> Pred UNKNOWN` | 9 | 9 |
| `Gold VIOLATED -> Pred SATISFIED` | 4 | 4 |
| `Gold SATISFIED -> Pred VIOLATED` | 0 | 0 |
| `Gold UNKNOWN -> Pred SATISFIED` | 17 | 18 |

| Nhãn | Support | A Precision · Recall · F1 | B Precision · Recall · F1 |
|---|---:|---:|---:|
| `SATISFIED` | 148 | 0.777 · 0.493 · 0.603 | 0.761 · 0.473 · 0.583 |
| `VIOLATED` | 9 | 0.000 · 0.000 · 0.000 | 0.000 · 0.000 · 0.000 |
| `MISSING` | 9 | 0.000 · 0.000 · 0.000 | 0.000 · 0.000 · 0.000 |
| `UNKNOWN` | 42 | 0.219 · 0.595 · 0.321 | 0.207 · 0.571 · 0.304 |

### Breakdown theo từng PDF

| PDF | Targets | A Đúng (Acc · Macro-F1) | B Đúng (Acc · Macro-F1) | B Confusion nổi bật |
|---|---:|---:|---:|---|
| `CA360_056` | 14 | 10/14 (71.43% · 0.4949) | 10/14 (71.43% · 0.4949) | 3/3 `VIOLATED` bị dự đoán `SATISFIED`; 1 `SATISFIED -> UNKNOWN` |
| `CA360_212` | 86 | 51/86 (59.30% · 0.3357) | 48/86 (55.81% · 0.3193) | 26 `SATISFIED -> UNKNOWN`; 11 `UNKNOWN -> SATISFIED`; 1 `VIOLATED -> SATISFIED` |
| `CA360_156` | 108 | 37/108 (34.26% · 0.1840) | 36/108 (33.33% · 0.1790) | 51 `SATISFIED -> UNKNOWN`; 5/5 `VIOLATED -> UNKNOWN`; 9/9 `MISSING -> UNKNOWN`; 7 `UNKNOWN -> SATISFIED` |

> **Nhận xét phân bố**: Hệ thống rơi vào trạng thái **bảo thủ cực đoan ở nhánh semantic** (55% rơi về `UNKNOWN`, `0/9` recall ở `VIOLATED` và `MISSING`), nhưng lại **dễ dãi sai ở hai đường tắt deterministic/full-review** (`22` false `SATISFIED` ở B, trong đó 10 đến từ `C07_FULL_DOCUMENT_REVIEW_V7` `ABSENT`, 4 đến từ `NO_LLM_EXACT_CONTENT_V1`, 2 từ `gia_ban=CONFLICT` bị bỏ qua, và số còn lại từ `C07_SEMANTIC_V16` thiếu witness mâu thuẫn).

---

## 3. Phase 3, 4 & 9 — Tổng hợp Root Cause Attribution (110 lỗi A / 114 lỗi B)

Toàn bộ 416 bản ghi lineage (208 tiêu chí × 2 nhánh) được xuất tại [`criterion_diagnostics.jsonl`](../data/private/c07_rca/criterion_diagnostics.jsonl) và bảng phân loại lỗi tại [`criterion_error_attribution.csv`](../data/private/c07_rca/criterion_error_attribution.csv), [`root_cause_summary.json`](../data/private/c07_rca/root_cause_summary.json). Mỗi tiêu chí không khớp Gold được gán **duy nhất 1 Primary Root Cause** (tổng khớp tuyệt đối **110** ở A và **114** ở B, **0** double counting); các nguyên nhân đồng hành được tách riêng vào `contributing`.

![Pareto Root Causes](../data/private/c07_rca/root_cause_pareto.png)

| Root cause | Count A | Count B | Confirmed (A / B) | Probable (A / B) | Affected classes (B) | Suggested fix |
|---|---:|---:|---:|---:|---|---|
| **RC08 — EVIDENCE_VALIDATION** | **46** | **54** | 46 / 54 | 0 / 0 | `SATISFIED->UNKNOWN` (44), `MISSING->UNKNOWN` (7), `VIOLATED->UNKNOWN` (3) | Sửa map `external_alias="E1"` trong validator (P0.1), sửa dead code repair `batch_size=1` (P0.2), và sửa prompt/schema phân biệt `quote_id` vs `external_evidence_ids` (P1.1) |
| **RC04 — RETRIEVAL** | **28** | **26** | 0 / 2 | 28 / 24 | `SATISFIED->UNKNOWN` (22), `UNKNOWN->SATISFIED` (4) | Tăng recall & giữ cả đoạn mâu thuẫn/chỗ trống thân–phụ lục trong `HybridRetrievalService` (P1.3) |
| **RC09 — FULL_DOCUMENT_REVIEW** | **18** | **18** | 8 / 8 | 10 / 10 | `VIOLATED->SATISFIED` (4), `UNKNOWN->SATISFIED` (6), `SATISFIED->UNKNOWN` (5), `VIOLATED->UNKNOWN` (2), `MISSING->UNKNOWN` (1) | Chặn auto-`SATISFIED` từ `ABSENT` thiếu xét ngoại lệ/chủ thể và nâng trần `full_review.calls >= 126` cho ca large (P1.2) |
| **RC07 — STRUCTURED_OUTPUT** | **5** | **4** | 5 / 4 | 0 / 0 | `SATISFIED->UNKNOWN` (4) | Kiểm soát output truncation & bật repair cho `batch_size=1` (P0.2) |
| **RC11 — BACKEND_REASONING** | **3** | **4** | 3 / 4 | 0 / 0 | `UNKNOWN->SATISFIED` (4) | Truyền C02 `CONFLICT` vào `gates.evidence_conflict` (P0.3) và thu hẹp short-circuit `content_verifier` (P0.4) |
| **RC03 — SCOPE_TEMPORAL** | **3** | **3** | 3 / 3 | 0 / 0 | `SATISFIED->UNKNOWN` (2), `MISSING->UNKNOWN` (1) | Bổ sung party-capacity policy có nguồn cho `FAM_MAINTENANCE_ACCOUNT` (P1.4) |
| **RC02 — DOCUMENT_INTELLIGENCE** | **2** | **2** | 2 / 2 | 0 / 0 | `UNKNOWN->SATISFIED` (2) | Phát hiện multi-value `CONFLICT` cho `dia_chi_ben_ban` và `land_address` ở C02 (P1.3) |
| **RC06 — LLM_SEMANTIC** | **2** | **1** | 1 / 0 | 1 / 1 | `SATISFIED->UNKNOWN` (1) | Làm rõ quy tắc `DRAFT_REVIEW` cho `TC_PV_DS439_02` (P1.1) |
| **RC13 — UNRESOLVED** | **3** | **2** | 0 / 0 | 0 / 0 | `UNKNOWN->SATISFIED` (2: `TC_PV_HYC040_03`, `TC_PV_HYC018_02` ở `CA360_156`) | Chạy đối chứng tách `RC04` vs `RC06` trên các ca chọn được một phần witness (`1/3`, `2/4`) |
| **RC01 / RC05 / RC10 / RC12 (Primary)** | **0** | **0** | 0 / 0 | 0 / 0 | — | Xuất hiện ở **contributing** (`RC12`: 77 B / 71 A; `RC01`: 4; `RC05`: 2 B / 1 A) |
| **Tổng Primary** | **110** | **114** | **68 / 73** | **39 / 39** | **UNRESOLVED: 3 / 2** | **Đối soát 100% với 110 (A) và 114 (B)** |

### Contributing causes & Phân rã đa chiều (B — 114 lỗi)
- **Contributing causes (có thể đếm lặp nhiều yếu tố trên 1 tiêu chí)**: `RC12` (**77** — chủ yếu do `repair_invalid_batches=True` unreachable ở `batch_size=1` trên 54 ca `RC08` và cap `110/126` trên `CA360_156`), `RC09` (**43** — các tiêu chí thuộc `CA360_156` không có matrix hoàn chỉnh), `RC08` (**16** — bị validation rejection kèm `RC04`/`RC09`), `RC04` (**14** — thiếu witness đi kèm với `RC08`/`RC07`), `RC01` (**4**), `RC05` (**2**), `RC11` (**2**), `RC03` (**1**).
- **Theo PDF (B)**: `CA360_056` = **4** (`RC09`: 3, `RC07`: 1); `CA360_212` = **38** (`RC08`: 21, `RC09`: 8, `RC04`: 5, `RC02`: 1, `RC06`: 1, `RC11`: 1, `RC07`: 1); `CA360_156` = **72** (`RC08`: 33, `RC04`: 21, `RC09`: 7, `RC11`: 3, `RC03`: 3, `RC13`: 2, `RC07`: 2, `RC02`: 1).
- **Theo Call kind (B)**: `primary` = **95**, `full_review` = **10**, `no_linked_chat` = **9** (`NO_LLM_EXACT_CONTENT_V1`, `NO_SELECTED_C06`, `BACKEND_SCOPE_CHECK_V1`).
- **Theo Criterion type (B)**: `NOI_DUNG_BAT_BUOC` = **47**, `DOI_CHIEU_CO_DIEU_KIEN` = **40**, `PROHIBITED_CLAUSE` = **24**, `CONTRACT_CONTENT` = **3**.
- **Theo Earliest failing stage (B)**: `C07 evidence validation` (**54**), `C06` (**26**), `C07 full review` (**18**), `C07 structured output` (**4**), `C04/C05` (**3**), `C02 extraction` (**2**), `C07 exact content` (**2**), `C07 source verification` (**2**), `UNRESOLVED` (**2**), `C07 LLM semantic` (**1**).

---

## 4. Phase 5 — Phân tích Chi tiết `UNKNOWN` & Giải phẫu `RC08`

### Correct vs Incorrect `UNKNOWN` & Gates dẫn đến Incorrect `UNKNOWN`
- **A**: `114` `UNKNOWN` gồm **25** Correct `UNKNOWN` và **89** Incorrect `UNKNOWN` (`75 SATISFIED`, `5 VIOLATED`, `9 MISSING`).
- **B**: `116` `UNKNOWN` gồm **24** Correct `UNKNOWN` và **92** Incorrect `UNKNOWN` (`78 SATISFIED`, `5 VIOLATED`, `9 MISSING`).
- Trên **92** Incorrect `UNKNOWN` của B ([`unknown_reason_breakdown.json`](../data/private/c07_rca/unknown_reason_breakdown.json)), các gate fail (đếm không loại trừ nhau): `absence_verified` (**92**), `coverage_complete` (**90**), `evidence_validated` (**79**), `source_verified` (**76**), `exceptions_resolved` (**76**), `scope_confirmed` (**3**). Lưu ý: khi `_proposal_observation()` từ chối một proposal vì `RC08`, `LLMObservationProvider.analyze()` (dòng 1080–1087) tạo `_unknown(...)` với các gate `source_verified`, `evidence_validated`, `exceptions_resolved` giữ `False`, nên 76 lỗi ở `exceptions_resolved` thực chất là hệ quả dây chuyền của fallback `RC08`/`RC07`, không phải 76 lỗi ngoại lệ độc lập (`RC10 = 0`).

### Funnel 11 bước cho luồng C07 Semantic

| Bước | Tên bước | A (Vào → Qua · Rớt) | B (Vào → Qua · Rớt) | Nguyên nhân rớt chính ở B |
|---|---|---:|---:|---|
| 1 | Total Gold assessed criteria | 208 → 208 · 0 | 208 → 208 · 0 | — |
| 2 | Eligible criteria (semantic work unit) | 208 → 167 · 41 | 208 → 167 · 41 | `EXACT_CONTENT`/`FULL_REVIEW` xử lý sớm (38); `RC03` `PV_HYC050` bị chặn (3) |
| 3 | Evidence available (`selected C06`) | 167 → 164 · 3 | 167 → 164 · 3 | `NO_SELECTED_C06` (3) |
| 4 | Evidence packaged (primary request) | 164 → 162 · 2 | 164 → 162 · 2 | `NUMERIC` / nhánh ngoài LLM primary (2) |
| 5 | LLM executed (HTTP 200 & `done=stop`) | 162 → 157 · 5 | 162 → 158 · 4 | `OUTPUT_TRUNCATED` / `INCOMPLETE_RESPONSE` (`RC07`: 4) |
| 6 | JSON valid | 157 → 157 · 0 | 158 → 158 · 0 | — |
| 7 | Schema valid | 157 → 157 · 0 | 158 → 158 · 0 | — |
| 8 | **Evidence validated** | **157 → 70 · 87** | **158 → 66 · 92** | **`UNREGISTERED_EXTERNAL_ID` (63), `FOREIGN_QUOTE_ID` (28), `EMPTY_QUOTE` (1)** |
| 9 | Observation verified (predicate/proposal) | 70 → 61 · 9 | 66 → 58 · 8 | Model trả `UNKNOWN` (`RC04`: 4, `RC09`: 2, `RC06`: 1, khác: 1) |
| 10 | Legal gates satisfied (`reason()`) | 61 → 54 · 7 | 58 → 52 · 6 | Thiếu `coverage_complete` (`CA360_156` `RC09`: 6) |
| 11 | Final determinate prediction | 54 → 54 · 0 | 52 → 52 · 0 | — |

### Giải phẫu cấu trúc `RC08` (Live replay 15 ca trong [`rc08_rejection_anatomy.json`](../data/private/c07_rca/rc08_rejection_anatomy.json))
Replay byte-exact (`15/15` khớp `X02.input_sha256`, `15/15` tái hiện đúng mã lỗi lịch sử) phơi bày **hai cơ chế hoàn toàn khác nhau** dưới nhãn `RC08`:
1. **Bug P0 của backend (3/3 ca `CA360_212` có `external_registry_metadata_only` khác rỗng: `TC_ACCOUNT_2015_01`, `TC_PV_DS418_01`, `TC_PV_HYC029_01`)**: `_package()` xuất `"external_alias": "E1"` trong `external_registry_metadata_only`, model trả `"external_evidence_ids": ["E1"]` kèm `quote_id` hoàn toàn hợp lệ, nhưng `_proposal_observation()` chỉ tra `bang_chung_id` và **từ chối sai `"E1"` bằng `UNREGISTERED_EXTERNAL_ID`**.
2. **Lỗi gán ID của `qwen3.5:4b` (các ca `CA360_156` và `FOREIGN_QUOTE_ID`)**:
   - **6/9** ca `UNREGISTERED_EXTERNAL_ID` đặt `legal_article_id` (`ART_*` / `DKPL*`) vào `external_evidence_ids` ngay cả khi `external_registry_metadata_only == []` và trong `evidence` đã chọn đúng `quote_id` (`has_quote_id=True`).
   - **3/9** ca (`TC_PV_HYC038_01`) đặt chuỗi dài 66 ký tự (truy xuất/hash ID) vào `external_evidence_ids`.
   - **4/4** ca `FOREIGN_QUOTE_ID` (`TC_PV_DS418_01`, `TC_PV_DS441_01`, `TC_PV_HYC037_02`, `TC_PV_HYC042_01`) đặt chuỗi 7 ký tự không phải `Q\d+` (`nonQ(len=7)`) vào trường `quote_id` dù `doan_id` thuộc tập `selected`.
   - **1/1** `EMPTY_QUOTE` (`TC_MODEL01_2022_11`) gửi `quote_id=None` và `trich_dan=""`.
   - Cả **92** lỗi ở B đều **không chạy lượt repair nào** vì `if self.repair_invalid_batches:` bị nhốt trong `if self.batch_size > 1:`.

---

## 5. Phase 6 — Đối chiếu Static A vs Workload-aware B

| Nhóm đối chiếu (N = 208) | Số lượng | Chi tiết |
|---|---:|---|
| A đúng & B đúng | **82** | — |
| A sai & B sai | **98** | — |
| **A đúng & B sai** | **16** | Gồm 13 `SATISFIED` biến thành `UNKNOWN` (11 dính `RC08`, 1 `OUTPUT_TRUNCATED`, 1 khác evidence) + 3 `UNKNOWN` biến thành false `SATISFIED` |
| **A sai & B đúng** | **12** | Gồm 9 `UNKNOWN -> SATISFIED` (A dính `RC08`, B qua validator) + 3 false `SATISFIED -> UNKNOWN` (2 B dính `RC08`, 1 khác evidence) |
| **Chênh lệch ròng** | **-4** | **`28` tiêu chí đổi nhãn** (`ab_prediction_diff.jsonl`) |

### Tại sao 28 tiêu chí đổi nhãn? (Workload-aware orchestration có gây regression không?)
- **Không có bằng chứng `workload-aware orchestration` gây regression chất lượng**:
  - Toàn bộ **28/28** ca đổi nhãn đều có `C07_SEMANTIC_V16` ở cả A và B với **cùng model digest, prompt version, `num_ctx=32768`, `num_predict=4096`, `batch_size=1`**, và **0** C07 budget/preflight rejection ở cả hai nhánh (B chỉ chặn đúng 1 lượt `C11` ở context `4.096`).
  - **25/28** ca là sự **đảo chiều validation (`RC08` hoặc `RC07`)**: **11** ca A qua & B rớt `RC08`, **1** ca A qua & B rớt `OUTPUT_TRUNCATED` (`TC_PV_HYC037_02`), **11** ca A rớt `RC08` & B qua, và **5** ca có `same_selected_chunk_text_multiset = False` (`CA360_212`: `TC_PV_HYC040_03`, `TC_PV_HYC042_01`, `TC_PV_HYC042_02`, `TC_PV_HYC037_02`, `TC_PV_HYC041_01`) do mỗi run end-to-end tái tạo `run_id`, `contract_id`, `doan_id`, `C06` và `full_review` độc lập (kèm `C06 strict witness hits` khác nhau: 243 ở A vs 245 ở B).
  - Trên **23/28** ca có `same_selected_chunk_text_multiset = True`, payload giữa A và B vẫn khác nhau ở **`run_id`, `hop_dong_id`, `yeu_cau_ca_id`, `doan_id`, `truy_xuat_id`** (nên `input_sha256` khác nhau giữa hai run), dẫn đến khác biệt token ID đầu vào của Qwen 4B vốn rất mong manh ở ranh giới phát sinh `RC08`.
  - **Thí nghiệm lặp lại cùng byte (`nondeterminism_probe` trong `rc08_rejection_anatomy.json`)**: Chạy lặp **3 lần liên tiếp** cùng một request byte-identical (`temperature=0, seed=42`) trên `CA360_156 TC_ACCOUNT_2021_01`, `CA360_156 TC_PV_HYC038_01`, và `CA360_212 TC_PV_HYC002_01` cho **1/3 unique `proposal_sha256`** trên cả 3 ca (100% deterministic khi đầu vào giống byte-for-byte).

---

## 6. Phase 7 — Điều tra Full-Document Review (`2/3` hoàn chỉnh)

Dữ liệu từ [`full_review_diagnostics.json`](../data/private/c07_rca/full_review_diagnostics.json):

| PDF | Tiles (valid / planned) | Cells (valid / planned) | Matrix finalized | Manifest & Hash | Target trong Gold 208 | Sai trên Target | Bị chặn `coverage_complete` (`RC09 CONFIRMED`) |
|---|---:|---:|---|---|---|---|---|
| `CA360_056` | 22 / 22 | 242 / 242 | **Có** | Khớp 100% | 11 | 3 | 0 |
| `CA360_212` | 85 / 85 | 918 / 918 | **Có** | Khớp 100% | 50 | 18 (A) / 21 (B) | 2 (A) / 1 (B) (`LOCAL_CONDITION=UNCERTAIN`) |
| `CA360_156` | **110 / 126** | **1.185 / 1.350** | **Không** | Chưa đăng ký artifact | 70 | **50** | **6 (A) / 7 (B)** |

- **Cùng một PDF (`CA360_156`) thiếu matrix ở cả A và B**: Nguyên nhân là `CALL_BUDGET_EXHAUSTED` tại đúng tile thứ `110` (policy giới hạn `full_review.calls = 110`, trong khi `CA360_156` có `14` chunk groups × `9` criterion batches = `126` tiles). Không có lỗi schema, manifest hay repair failure trên 110 tile đã chạy.
- **Tác động tách bạch trên 50 tiêu chí sai của `CA360_156` targets**: Chỉ **7** ca (B) / **6** ca (A) bị chặn trực tiếp bởi thiếu `coverage_complete`/`absence_verified` (bao gồm `TC_PV_HYC006_01`, `TC_PV_HYC007_01` Gold `VIOLATED`, `TC_MODEL01_2022_19` Gold `MISSING` và nhóm `PROHIBITED_CLAUSE` Gold `SATISFIED`); **43** ca còn lại thất bại do `RC08` / `RC04` / `RC07` ở nhánh semantic trước khi tới bước gating `coverage_complete`.
- **Vấn đề chất lượng `ABSENT -> SATISFIED` trên các matrix ĐÃ hoàn chỉnh (`CA360_056`, `CA360_212`)**: Trên 10 tiêu chí (`CA360_056`: `TC_PV_HYC004_01`, `TC_PV_HYC006_02`, `TC_PV_HYC011_01` Gold `VIOLATED`; `CA360_212`: `TC_PV_HYC004_01` Gold `VIOLATED` và `TC_PV_HYC005_01`, `TC_PV_HYC010_01`, `TC_PV_HYC006_01`, `TC_PV_HYC006_02`, `TC_PV_HYC054_01`, `TC_PV_HYC054_02` Gold `UNKNOWN`), full-review trả `ABSENT` và `admit_document_decisions()` tự động phát `SATISFIED` bỏ qua hoàn toàn các sắc thái chủ thể/ngoại lệ/mâu thuẫn.

---

## 7. Phase 8 — Kết quả Thí nghiệm Đối chứng Có Kiểm Soát (`E0`–`E4`)

### E0 & E1 — Oracle Evidence (Live `qwen3.5:4b`, 12 tiêu chí `CA360_156`)
Tập đối chứng (`oracle_evidence_results.json`): `6 SATISFIED`, `4 VIOLATED`, `1 MISSING`, `1 UNKNOWN` (`10` ca can thiệp bổ sung witness từ C02 vào C06 FINAL, `2` control giữ nguyên input).

| Nhóm | Metric | E0-frozen | E0-replay (byte-exact) | E1-oracle-evidence |
|---|---|---:|---:|---:|
| **All (N = 12)** | Correct / Accuracy | 1/12 (**8.33%**) | 1/12 (**8.33%**) | **3/12 (25.00%)** |
| | Macro-F1 / `UNKNOWN` rate | 0.0625 / 83.33% | 0.0625 / 83.33% | **0.1705** / 83.33% |
| **Intervention (N = 10)** | Correct / Accuracy | 0/10 (**0.00%**) | 0/10 (**0.00%**) | **2/10 (20.00%)** |
| **Controls (N = 2)** | Correct / Accuracy | 1/2 (50.00%) | 1/2 (50.00%) | 1/2 (50.00%) |

- **Phân tích nhân quả E1**: `TC_PV_HYC038_01` (Gold `SATISFIED`) chuyển từ `UNKNOWN (UNREGISTERED_EXTERNAL_ID)` sang `SATISFIED` với observation qua kiểm tra hợp lệ (`CONFIRMED RC04`); `TC_PV_HYC001_01` (Gold `UNKNOWN`) chuyển từ false `SATISFIED` sang `UNKNOWN` đúng Gold (nhưng thông qua fallback `UNREGISTERED_EXTERNAL_ID`, chưa phải observation `UNKNOWN` được chấp nhận). Trong 8 ca can thiệp còn lại: **5 ca vẫn kẹt `RC08`** (`FOREIGN_QUOTE_ID` hoặc `UNREGISTERED_EXTERNAL_ID`), **2 ca kẹt `OUTPUT_TRUNCATED` (`RC07`)** (`TC_MODEL01_2022_05`, `TC_MODEL01_2022_12`), và **1 ca `TC_PV_HYC006_01` (Gold `VIOLATED`) model trả `UNKNOWN` (`RC09`/`RC06`)**.
- **Tách Retrieval vs Packaging**: Packaging (`_package()`) bảo toàn 100% witness được C06 chọn; do đó phần hạn chế của `E1` chứng minh **Retrieval (`RC04`) là nghẽn thật sự, nhưng sửa Retrieval đơn độc không mở khóa được kết quả nếu `RC08` và `RC07` trên `4B` chưa được xử lý**.

### E2 — Oracle Facts, Scope & Local Applicability (Offline, dùng validator và reasoner thật)
Kết quả lưu tại [`oracle_facts_results.json`](../data/private/c07_rca/oracle_facts_results.json):
- **E2a (C02 `CONFLICT` propagation)**:
  - `TC_PV_HYC020_01` (`CA360_156` & `CA360_212`): Khi truyền `gia_ban=CONFLICT` từ C02 vào `gates.evidence_conflict=True`, kết quả chuyển từ false `SATISFIED` (`E0`) sang **`UNKNOWN` (`2/2` khớp Gold)**.
  - `TC_PV_HYC039_02` (`CA360_156`): Khi `profile.facts` có đủ 2 giá trị mâu thuẫn của `dia_chi_ben_ban`, `content_verifier.py` ngừng admit false `SATISFIED` (`True -> False`).
- **E2b (Scope/Party Capacity — `FAM_MAINTENANCE_ACCOUNT`, `CA360_156`)**: Thêm kiểm tra có nguồn cho `ben_ban_la_chu_dau_tu` và `ben_mua_la_ca_nhan` chuyển `PV_HYC050` từ `scope=UNKNOWN / applicability=UNKNOWN` sang `MATCH / CONFIRMED` (`3/3` criteria có `local_applicability=MATCH`), giữ nguyên version `PV_HYC050`.
- **E2c (Local Applicability — `CA360_212 TC_PV_DS442_02`)**: Đặt `local_applicability="MATCH"` (mô phỏng `LOCAL_CONDITION` đã resolve) chuyển dự đoán từ `UNKNOWN` sang **`SATISFIED` (khớp Gold)**.

### E3 — Oracle Observation (Offline, tất cả 4 lớp nhãn qua full validators + `reason()`)
Kết quả lưu tại [`oracle_observation_results.json`](../data/private/c07_rca/oracle_observation_results.json):
- **`SATISFIED` (`3/3`)**: `TC_PV_HYC038_01`, `TC_PV_DS441_01`, `TC_PV_DS442_01` chuyển `UNKNOWN -> SATISFIED`.
- **`VIOLATED` (`5/5`)**: `CA360_056` (`TC_PV_HYC004_01`, `TC_PV_HYC006_02`, `TC_PV_HYC011_01`) và `CA360_156` (`TC_PV_HYC037_02`, `TC_MODEL01_2022_12`) đều đi qua `_proposal_observation`, `automatic_review`, `build_verified_observation`, `subject_supported`, và `reason()`, trả về **`VIOLATED` (`5/5` khớp Gold)**.
- **`MISSING` (`2/2`)**: `CA360_156` (`TC_MODEL01_2022_11`, `TC_PV_HYC029_01`) bị reasoner chặn đúng thành `UNKNOWN` khi `coverage_complete=False, absence_verified=False`, và chuyển sang **`MISSING` (`2/2` khớp Gold)** khi các gate vắng mặt được thỏa mãn.
- **`UNKNOWN` (`1/1`)**: `TC_PV_HYC001_01` trả `UNKNOWN`.
- **Alias Echo & Bug Probe**: **6.653/6.653** quote aliases khôi phục nguyên văn `0` lỗi; `external_alias_bug_probe` tái hiện `_package()` phát `"E1"` và `_proposal_observation()` ném `UNREGISTERED_EXTERNAL_ID`.

### E4 — Đối chứng Model (`qwen3.5:4b-q4_K_M` vs `qwen3.5:9b-q4_K_M`, 10 tiêu chí `CA360_156`)
Cả hai chạy trên cùng `32.768/4.096`, `temperature=0`, `seed=42`, `think=False`, cùng `model_neutral_request_sha256`, `127.086` input tokens ([`model_comparison_results.json`](../data/private/c07_rca/model_comparison_results.json)):

| Chỉ số trên cùng 10 request | `qwen3.5:4b-q4_K_M` | `qwen3.5:9b-q4_K_M` |
|---|---:|---:|
| JSON & Schema hoàn chỉnh | 9/10 (`1 INCOMPLETE_RESPONSE`) | **10/10** |
| Lỗi `RC08` (`UNREGISTERED_EXTERNAL_ID` + `FOREIGN_QUOTE_ID`) | **7** (`3` + `4`) | **0** (`1 QUOTE_MISMATCH`) |
| Observation qua validation (`candidate_verified`) | 2/10 (**20%**) | **9/10 (90%)** |
| C07 khớp Gold | **3/10 (30%)** | **5/10 (50%)** |
| Macro-F1 (trên tập 10 ca: `7 SAT`, `2 VIO`, `1 UNK`) | 0.2222 | **0.3333** |
| Gold `VIOLATED` đúng (`N=2`) | **0/2** | **0/2** (`1` false `SATISFIED`, `1` `UNKNOWN`) |
| Tổng Output Tokens / Latency inference | 9.801 / **130.812s** | 8.783 / **633.422s (4.84×)** |
| Peak GPU VRAM / CPU RAM offload ước tính | **5.441 MiB** / **0 B** | **7.069 MiB** / **1.770.426.202 B (~1.65 GiB)** |

> **Kết luận về 9B**: `9B` loại bỏ gần như hoàn toàn lỗi tuân thủ format ID (`RC08` 7 → 0) nhưng **chỉ đạt 50% accuracy và 0/2 `VIOLATED`**, trong khi chậm hơn **4.84 lần** do tràn 1.65 GiB lên RAM hệ thống trên GPU 8 GB. Do đó **chưa nên chuyển sang 9B** cho toàn pipeline; ưu tiên sửa P0/P1 trên `4B` trước.

---

## 8. Phase 10 — Lộ trình Cải tiến (Tóm tắt, chi tiết tại [`improvement_backlog.md`](../data/private/c07_rca/improvement_backlog.md))

- **P0 (Correctness Bugs — Làm ngay)**: (P0.1) Map `external_alias="E1"` trong `_proposal_observation()`; (P0.2) sửa dead code `repair_invalid_batches=True` cho `batch_size=1`; (P0.3) truyền C02 `CONFLICT` facts vào `gates.evidence_conflict`; (P0.4) thu hẹp short-circuit `content_verifier.py` đối với điều khoản còn `[...]` hoặc địa chỉ chưa đối chiếu mâu thuẫn.
- **P1 (Quality Bottlenecks)**: (P1.1) Sửa prompt/schema `C07_SEMANTIC_V17` loại bỏ nhầm lẫn `ART_*`/`DKPL*` vào `external_evidence_ids` và `non-Q` vào `quote_id`; (P1.2) sửa false `ABSENT -> SATISFIED` của `admit_document_decisions` / full review và nâng trần `full_review.calls >= 126` cho ca large; (P1.3) cải thiện `C06` recall cho conflict/blank witnesses và `C02` multi-value conflict cho địa chỉ; (P1.4) bổ sung party-capacity check có nguồn cho `PV_HYC050`.
- **P2 (Optimization)**: Đánh giá lại `4B` sau khi đạt gate P0/P1, rồi mới xem xét routing `9B` có mục tiêu hoặc tuning ngân sách.

---

## 9. Trả lời Trực tiếp 20 Câu hỏi Bắt buộc (Mục 18)

1. **Tại sao C07 chỉ khớp Gold 94/208?**
   Vì 114 lỗi trên Gold DEV bị chi phối bởi ba nghẽn chính: (a) **54/114** lỗi bị validator từ chối ở `RC08` (do 4B điền nhầm `ART_*`/`non-Q` ID kết hợp bug P0 không map `E1` và dead code repair ở `batch_size=1`), (b) **26/114** lỗi `RC04` do C06 bỏ sót/chọn thiếu witness gốc hoặc đoạn mâu thuẫn, và (c) **18/114** lỗi `RC09` do full-document review phát `ABSENT` sai (10 ca) hoặc bị cắt ngang tại `110/126` tiles (8 ca `coverage`/`condition`), cộng thêm các lỗi `RC07` (4), `RC11` (4), `RC03` (3), `RC02` (2), `RC06` (1), `RC13` (2).
2. **Phân bố nhãn dự đoán hiện tại là gì?**
   Trên 208 tiêu chí: **A** dự đoán `94 SATISFIED`, `0 VIOLATED`, `0 MISSING`, `114 UNKNOWN` (`54.81%`); **B** dự đoán `92 SATISFIED`, `0 VIOLATED`, `0 MISSING`, `116 UNKNOWN` (`55.77%`).
3. **Bao nhiêu `UNKNOWN` đúng và bao nhiêu `UNKNOWN` sai?**
   **A**: **25** `UNKNOWN` đúng Gold và **89** `UNKNOWN` sai Gold (`75 SATISFIED`, `5 VIOLATED`, `9 MISSING`). **B**: **24** `UNKNOWN` đúng Gold và **92** `UNKNOWN` sai Gold (`78 SATISFIED`, `5 VIOLATED`, `9 MISSING`).
4. **Trong 114 lỗi (B), bao nhiêu lỗi thuộc từng root cause?**
   `RC08`: **54** (`54 CONFIRMED`); `RC04`: **26** (`2 CONFIRMED`, `24 PROBABLE`); `RC09`: **18** (`8 CONFIRMED`, `10 PROBABLE`); `RC07`: **4** (`4 CONFIRMED`); `RC11`: **4** (`4 CONFIRMED`); `RC03`: **3** (`3 CONFIRMED`); `RC02`: **2** (`2 CONFIRMED`); `RC06`: **1** (`1 PROBABLE`); `RC13`: **2** (`2 UNRESOLVED`). Tổng = **114**.
5. **Retrieval có phải bottleneck lớn nhất không?**
   **Không phải lớn nhất tính theo số lượng primary** (`26/114` vs `54/114` của `RC08`), nhưng là **bottleneck đầu dòng trọng yếu thứ hai** (ảnh hưởng tổng cộng `40` lỗi gồm `26` primary + `14` contributing ở B) và phải giải quyết song song với `RC08` (như E1 đã chứng minh).
6. **Evidence Packaging có làm mất evidence đã tìm được không?**
   **Không.** Trên **162/162** gói semantic Gold DEV (100% sau khi khôi phục thứ tự khóa `scores` từ JSONB), `_package()` bảo toàn toàn bộ chunk đã chọn của C06; chỉ ghi nhận đóng góp `RC05` ở `2` ca `TC_PV_HYC020_01` do `_package()` không truyền danh sách `CONFLICT` facts từ C02.
7. **Bao nhiêu observation bị validator từ chối và vì sao?**
   Tại bước 8 của funnel semantic: **87** trường hợp ở A (`56 UNREGISTERED_EXTERNAL_ID`, `30 FOREIGN_QUOTE_ID`, `1 FOREIGN_EVIDENCE`) và **92** trường hợp ở B (`63 UNREGISTERED_EXTERNAL_ID`, `28 FOREIGN_QUOTE_ID`, `1 EMPTY_QUOTE`), trong đó `54` ca là primary `RC08` và `16` ca đi kèm các lỗi khác ở B. Nguyên nhân gồm: (i) bug backend không nhận `external_alias="E1"` (`3/3` ca `CA360_212` có registry), và (ii) Qwen 4B đặt `legal_article_id`/`hash` vào `external_evidence_ids` hoặc `nonQ(len=7)` vào `quote_id`.
8. **Validator có đang từ chối sai observation hợp lệ không?**
   **Có ở một điểm cụ thể (`external_alias="E1"`)**, đã tái hiện live `3/3` trên `CA360_212` (`TC_ACCOUNT_2015_01`, `TC_PV_DS418_01`, `TC_PV_HYC029_01`) và kiểm chứng unit test. Ngược lại, **quote catalog validator không từ chối sai**: echo test kiểm tra **6.653/6.653** quote aliases hợp lệ đạt 100%, và các ca `FOREIGN_QUOTE_ID`/`UNREGISTERED_EXTERNAL_ID` trên `CA360_156` thực sự do model phát ID sai schema/nguồn.
9. **Backend Reasoner có đang xử lý sai observation hợp lệ không?**
   **`criterion_reasoner.reason()` hoạt động đúng trên cả 4 lớp trong E3** (`SATISFIED` 3/3, `VIOLATED` 5/5, `MISSING` 2/2 khi đủ coverage/absence gates, `UNKNOWN` 1/1). Tuy nhiên, **tầng chuẩn bị đầu vào trước reasoner có 2 bug xác minh (`RC11`)**: `SourceFactVerifier` bỏ qua `CONFLICT` facts từ C02 (`gia_ban` -> `2` ca `TC_PV_HYC020_01`), và `content_verifier.py` short-circuit `SATISFIED` chỉ từ `ngay_ban_giao_du_kien` (`TC_PV_HYC022_01`, `TC_PV_HYC043_01`).
10. **Full-review matrix chưa hoàn chỉnh ảnh hưởng bao nhiêu criterion?**
    Trên `CA360_156` (`110/126` tiles, thiếu `165` ô), trong `70` target thuộc Gold DEV (`50` ca sai), **7** lỗi ở B (**6** ở A) bị chặn trực tiếp bởi gate `coverage_complete`/`absence_verified` (gồm `2` `VIOLATED`, `1` `MISSING` `TC_MODEL01_2022_19`, và `4` `SATISFIED`). Ngoài ra còn **10** lỗi `ABSENT -> SATISFIED` trên 2 ma trận *đã* hoàn chỉnh (`CA360_056`, `CA360_212`) và **1** lỗi `LOCAL_CONDITION=UNCERTAIN` (`TC_PV_DS442_02`).
11. **C02 và Scope/Temporal có ảnh hưởng đáng kể không?**
    Số lỗi trực tiếp nhỏ (`RC02 = 2`, `RC03 = 3`, tổng `5/114` = 4.4%), nhưng `RC02` gián tiếp gây ra `2` false `SATISFIED` ở `dia_chi_ben_ban`/`land_address`, `C02` `gia_ban=CONFLICT` bị `SourceFactVerifier` bỏ rơi gây thêm `2` false `SATISFIED`, và `RC03` khóa cứng toàn bộ `3/3` tiêu chí của `PV_HYC050`.
12. **Qwen3.5 4B có thực sự là bottleneck không?**
    **Có ở năng lực tuân thủ ID binding (`RC08`: 7/10 ca bị reject ở 4B vs 0/10 `RC08` ở 9B trong E4)** và một phần ở `VIOLATED`/ngữ nghĩa. Tuy nhiên `4B` **không phải bottleneck duy nhất** và việc `4B` bị mất nhiều kết quả còn do backend thiếu map `E1` và dead code repair ở `batch_size=1`.
13. **Có nên chuyển sang Qwen3.5 9B không?**
    **Chưa.** Trên phần cứng RTX 3070 Ti 8 GB, `9B` tràn ~1.65 GiB lên RAM, chậm hơn **4.84×** (`633.4s` vs `130.8s` cho 10 request) và trong E4 vẫn đạt **0/2 `VIOLATED`** (`50%` accuracy). Phải sửa P0/P1 trên `4B` trước.
14. **Vì sao A và B có kết quả khác nhau?**
    Có **28** tiêu chí đổi nhãn (`16` A đúng B sai, `12` A sai B đúng → ròng `-4`). **25/28** là do một nhánh qua được validation còn nhánh kia bị `RC08` (`24`) hoặc `OUTPUT_TRUNCATED` (`1`), và **5/28** có tập chunks C06 chọn khác nhau giữa hai run end-to-end. Thử nghiệm lặp lại cùng byte (`3×`) đạt **100% deterministic (`1/3` unique hash)**, chứng minh khác biệt đến từ ID/artifact tái tạo theo từng run và độ nhạy của `4B` ở bước sinh ID.
15. **Workload-aware orchestration có gây regression không?**
    **Không.** Không có bất kỳ preflight/budget/timeout failure nào xảy ra ở nhánh C07 của B; chênh lệch `-4` không bắt nguồn từ cơ chế điều phối workload-aware.
16. **Nếu cung cấp Oracle Evidence (E1), chất lượng cải thiện bao nhiêu trên matched subset?**
    Trên tập 12 tiêu chí `CA360_156`, accuracy tăng từ **1/12 (8.33%, Macro-F1 `0.0625`) lên 3/12 (25.00%, Macro-F1 `0.1705`)**; trên 10 tiêu chí can thiệp tăng từ **0/10 (0%) lên 2/10 (20%)**, trong khi 7/10 ca còn lại vẫn bị chặn bởi `RC08` (5) và `RC07` (2).
17. **Nếu cung cấp Oracle Observation (E3), Backend Reasoner đạt chất lượng như thế nào?**
    Đạt **100% chính xác trên tất cả các lớp thử nghiệm** (`SATISFIED` 3/3, `VIOLATED` 5/5, `MISSING` 2/2 khi đủ absence gates và bị chặn đúng thành `UNKNOWN` khi thiếu gates, `UNKNOWN` 1/1), chứng minh `criterion_reasoner.reason()` không bị lỗi logic trên các ca này.
18. **Ba thay đổi có priority cao nhất tiếp theo là gì?**
    (1) **Sửa cụm bug P0** (`external_alias="E1"` map, sửa dead code repair `batch_size=1`, truyền C02 `CONFLICT` vào `evidence_conflict`, thu hẹp short-circuit `content_verifier.py`); (2) **Sửa lỗi gán ID `RC08` ở `C07_SEMANTIC`** kết hợp nâng trần & sửa false `ABSENT -> SATISFIED` của **Full-Document Review (`RC09`)**; (3) **Nâng recall C06 cho các đoạn mâu thuẫn/chỗ trống (`RC04`)** và party-capacity `PV_HYC050` (`RC03`).
19. **Có đủ điều kiện chạy benchmark toàn bộ 360 hợp đồng chưa?**
    **Chưa.** Chưa thể mở rộng sang 360 hợp đồng khi Macro-F1 B chỉ đạt `0.2218`, recall `VIOLATED` và `MISSING` bằng `0`, `CA360_156` chưa hoàn thành full-review matrix, và 4 bug P0 chưa được vá.
20. **Những vấn đề nào vẫn chưa được xác minh?**
    (a) **2** lỗi `RC13 (UNRESOLVED)` ở B (`CA360_156 TC_PV_HYC040_03`, `TC_PV_HYC018_02`, và 3 ở A gồm thêm `CA360_212 TC_PV_DS437_02`) chưa có counterfactual tách riêng liệu model miss do thiếu phần witness còn lại hay do semantic; (b) các body response thô (raw LLM proposals) của lần chạy pilot A/B lịch sử không còn lưu để đối chiếu trực tiếp từng proposal hash lịch sử; (c) hiệu quả của repair khi sửa dead code `batch_size=1` chưa được đo end-to-end với cap `recovery=16`; (d) tác động trên tập `VALIDATION` độc lập sau khi sửa P0/P1.

---

## 10. Lệnh Tái lập & Danh mục Artifacts

```powershell
$pilot = "data/private/llm_orchestration/paired-dev"
$sel = "data/private/llm_orchestration/pilot-selection.json"
$out = "data/private/c07_rca"
python -m scripts.diagnose_c07_rc08_and_ab --pilot $pilot --selection $sel --diagnostics "$out/criterion_diagnostics.jsonl" --output $out
python -m scripts.audit_c07_rca --pilot $pilot --selection $sel --gold-archive data/private/llm_workload_profile/GOLD_MASTER_EVALUATOR_360_OF_360.zip --output $out
python -m scripts.verify_c07_oracles --pilot $pilot --selection $sel --output $out
python -m scripts.replay_c07_rca --pilot $pilot --selection $sel --diagnostics "$out/criterion_diagnostics.jsonl" --policy data/private/llm_orchestration/policy-workload.json --output "$out/oracle-evidence-v2"
python -m scripts.compare_c07_models --pilot $pilot --selection $sel --diagnostics "$out/criterion_diagnostics.jsonl" --output "$out/model-comparison-v2"
python -m scripts.plot_c07_rca --summary "$out/root_cause_summary.json" --output "$out/root_cause_pareto.png"
pytest backend/tests/unit/test_c07_rca_regressions.py backend/tests/unit/test_llm_observations.py backend/tests/unit/test_content_verifier.py backend/tests/unit/test_source_verifier.py
```

Artifacts tại `data/private/c07_rca/`: `benchmark_verification.json`, `confusion_matrix_static.json`, `confusion_matrix_workload_aware.json`, `criterion_diagnostics.jsonl`, `criterion_error_attribution.csv`, `unknown_reason_breakdown.json` (kèm `_static.json`, `_workload_aware.json`), `ab_prediction_diff.jsonl`, `ab_summary.json`, `full_review_diagnostics.json`, `rc08_rejection_anatomy.json`, `oracle_evidence_results.json`, `oracle_facts_results.json`, `oracle_observation_results.json`, `model_comparison_results.json`, `root_cause_summary.json`, `root_cause_pareto.png`, `improvement_backlog.md`. Unit regression tests tại [`test_c07_rca_regressions.py`](../backend/tests/unit/test_c07_rca_regressions.py).
