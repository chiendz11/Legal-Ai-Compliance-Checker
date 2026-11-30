# Profiling tải LLM và năng lực phần cứng

Ngày đo 24/11/2026, múi giờ Việt Nam. Baseline mã ứng dụng là `c3aea11689724d4ce34cebd5bda7d74d68fdbc5b` trên `main`. Mọi inference được thực hiện qua Ollama 0.40.17 trên loopback bằng `qwen3.5:4b-q4_K_M`, digest `d8b0f5e9760cd1682034f292d7ef72ec46f432149be0df7574bf2d6e92e38c04`. PostgreSQL 17.10 chạy trên instance benchmark riêng. Knowledge snapshot là `4ab2d7ea296ea908e25c09fcb6d5f073f1ebe1917678b36390f803b1c725804a`.

**Kết luận.** 32K f16 là cấu hình triển khai phù hợp cho workload đã đo. C07 là stage nặng nhất. Ở Gold DEV, C07 batch 1 hoàn tất 9/9 primary với output ≤ 1.406 token. Trong replay, batch 2 vẫn bị cắt ở cả 8.192 token và batch 8 bị Ollama từ chối vì context. 64K chạy thành công với 57.049 input token trên GPU thật, nhưng chưa có lý do chọn 64K cho profile batch 1. Dữ liệu đủ để chọn static baseline và thiết kế guard theo loại tải. Nó chưa đủ để cố định hệ số adaptive hay kết luận cải thiện legal accuracy do batching.

Hoàn tất và chấm offline **9/9 Gold DEV** theo C01 R14. Phạm vi này thuộc release 360 ca. Cả hai đợt Runtime và Gold đều đến C13, mỗi đợt 9 ca. Một đợt Gold đầu bị lỗi instrumentation khi identifier của full-review tile là alias kèm criterion dạng chuỗi. Lỗi được sửa ở trace adapter và đợt đó được giữ riêng. [Artifact đợt lỗi](../data/private/llm_workload_profile/gold-dev/workload-summary.json)

## Audit các luồng gọi model

| Luồng | Đơn vị công việc và prompt | Ngân sách, retry và fallback | Kiểm tra deterministic sau model |
|---|---|---|---|
| C02 | `SemanticDocumentExtractor.extract` chọn cửa sổ tối đa 1.400 ký tự từ chunk thật theo trường thiếu và từ khóa. `DI_SEMANTIC_V1` gửi tối đa 4 đề xuất theo `FactProposals`. | `DOCUMENTS_EXTRACTOR=hybrid` bật nhánh Ollama. Mỗi lượt là một cửa sổ. Mặc định 2 cửa sổ, timeout 240 giây/request, tổng thời gian extractor 480 giây, `num_ctx=4096`, `num_predict=512`. Cache theo digest model, prompt, schema, payload và options có thể phục vụ lại kết quả mà không gọi HTTP. | Trường và chunk đúng ID, nguyên văn xuất hiện đúng một lần, giá trị nằm trong quote, đơn vị đúng. Quy tắc giữ quyền ưu tiên khi merge. Giá trị Qwen được ghi `DERIVED_REVIEW_PENDING` hoặc `CONFLICT`. [Extractor](../backend/src/legal_checker/modules/documents/semantic_extractor.py), [adapter](../backend/src/legal_checker/modules/documents/ollama_client.py) |
| C07 semantic | `_package` kết hợp criterion, rule, legal article, ngoại lệ, profile và selected FINAL C06. `C07_SEMANTIC_V16` dùng `SemanticProposal` khi batch 1. Batch lớn hơn chia sẻ source text và dùng alias cục bộ với schema `proposals`. | `ASSESSMENT_LLM_MAX_CONTEXT_CHARS` giới hạn ký tự JSON, `ASSESSMENT_LLM_BATCH_SIZE` hỗ trợ 1–8, `ASSESSMENT_LLM_MAX_CALLS` đếm criterion analyses. Adapter Ollama hỗ trợ `num_ctx` tới 32.768 và `num_predict` tới 8.192. Một HTTP chat mỗi lần gọi adapter. Workflow có repair theo criterion cho một số lỗi schema hoặc evidence của batch. | Kiểm tra item/quote ownership, exact span, scope, version, điều kiện, ngoại lệ và evidence support. C06 hit và `SUCCESS` trong X02 chỉ là bằng chứng của các bước tương ứng. Reasoner giữ `UNKNOWN` khi gates thiếu. [Provider](../backend/src/legal_checker/modules/compliance/llm_observations.py), [batching](../backend/src/legal_checker/modules/compliance/batching.py), [adapter](../backend/src/legal_checker/shared/llm/ollama_client.py), [reasoner](../backend/src/legal_checker/modules/compliance/criterion_reasoner.py) |
| C07 auxiliaries | Full-document review `C07_FULL_DOCUMENT_REVIEW_V7` lập ma trận nhóm chunk × criterion, có target eligibility và source coverage riêng. Adverse evidence recheck xem lại đề xuất `VIOLATED`. Micro-NLG diễn đạt kết quả số đã được backend tính. | Full review ghi chi phí theo tiêu chí trong mỗi nhóm, repair và adaptive split hiện hữu có thể tăng chi phí. Phần đã dùng được trừ khỏi ngân sách semantic. Adverse recheck và micro-NLG có đường gọi và accounting riêng. | Full review cần đủ manifest chunk, criterion, binding và artifact theo snapshot. Adverse recheck cần `SUPPORTED` để chấp nhận đề xuất vi phạm. Micro-NLG giữ kết quả số gốc. [Workflow](../backend/src/legal_checker/workflows/integrated.py), [full review](../backend/src/legal_checker/modules/compliance/document_review.py), [adverse review](../backend/src/legal_checker/modules/compliance/adverse_evidence.py) |
| C11 | `C11_PERSONALIZATION_V1` nhận một khuyến nghị đã tạo bằng template, kèm binding, nguồn đã định danh và văn bản gốc. Schema `PersonalizedRecommendation` yêu cầu một chuỗi. | `C11_PERSONALIZATION=ollama`. Mặc định 10 calls, 600 giây/run, 12.000 ký tự input, 240 giây/request, 4.096 context và 512 output. Adapter cho phép tăng output tới 1.024. Fallback dùng văn bản template đã có. | Validator giữ hành động, mức độ, ngữ cảnh xác minh, trích dẫn và dữ kiện. Từ chối bổ sung số, nguồn hoặc kết luận. `APPLIED`, `FALLBACK`, `SKIPPED_BUDGET` thuộc tầng nghiệp vụ. [Prompt](../backend/src/legal_checker/modules/recommendations/personalization/prompt.py), [service](../backend/src/legal_checker/modules/recommendations/personalization/service.py), [validator](../backend/src/legal_checker/modules/recommendations/personalization/validator.py) |

**Config precedence.** Khi truyền `Settings` vào `create_app` như harness, composition root dùng settings đó. Luồng mặc định lấy biến môi trường tiến trình, nạp `.env` với `override=False` rồi áp dụng defaults. Ba cấu hình provider độc lập. Trong các adapter Ollama, `num_ctx` và `num_predict` được gửi rõ trên từng request, với `think=false`. Config retry của OpenAI không điều khiển transport Ollama. Các phép đo sử dụng localhost và provider pin. [Settings](../backend/src/legal_checker/core/config.py), [composition root](../backend/src/legal_checker/api/dependencies.py)

Repo còn hỗ trợ C07 `offline`, `openai` và `groq`, cùng adapter `openai` cho C02/C11. Hai adapter sau giữ schema và validator của stage. Adapter API dùng timeout cho từng attempt, deadline tổng và exponential backoff giới hạn cho lỗi transport retryable, tôn trọng `Retry-After` nếu thời gian còn lại cho phép. Bản ghi X02 được tạo theo từng attempt. Các nhánh API này nằm ngoài phép đo thời gian và token Ollama. [API transport](../backend/src/legal_checker/shared/llm/client.py), [C02 API adapter](../backend/src/legal_checker/modules/documents/openai_client.py), [C11 API adapter](../backend/src/legal_checker/modules/recommendations/personalization/openai_client.py)

**Đơn vị đếm.** Một criterion, cửa sổ C02 hoặc khuyến nghị là một work unit. Một batch semantic có thể chứa nhiều work unit và phát sinh một HTTP `/api/chat`. Repair và adverse check có thể thêm chat. `/api/tags` là lookup digest và được ghi riêng. Fallback tạo kết quả từ rule, `UNKNOWN` hoặc template khi nhánh LLM thất bại hoặc hết ngân sách. X02 ghi mỗi lần thử thật và hash, còn các quyết định skip ở tầng nghiệp vụ nằm trong diagnostics.

**Checkpoint và resume.** `workflow_runs` lưu trạng thái, lease và stage transitions. `draft_json` và C13 được ghi cùng transaction khi hoàn tất. Runner có thể recover receipt bằng GET sau lỗi đọc báo cáo khi run đã commit. Luồng inline chưa có resume từng batch. C07 CLI có cơ chế đọc C06/C02 với snapshot pin và replay proposal đã lưu, yêu cầu liên kết nguồn và review hợp lệ. Harness replay trên checkpoint live phân nhánh run ID và nối lại selected FINAL C06 bằng helper repo. [Repository](../backend/src/legal_checker/modules/assessments/runs.py), [worker runner](../backend/src/legal_checker/workflows/runner.py), [C07 checkpoint](../backend/src/legal_checker/modules/compliance/input_repository.py)

## Chọn 9 PDF đại diện

Chấm thứ hạng tương đối trên 240 ca `DEV/CORPUS` trong runtime seed. Mỗi ca có điểm tổng của các percentile theo section paths, số chunk, chunk dài nhất, số criterion đã resolve, criterion có selected evidence, kích thước contract evidence, legal evidence, điều kiện và ngoại lệ. Chia thành ba tertile và chọn ba điểm trải trong từng tertile, ưu tiên hai ca pilot cũ. Số trang dùng để mô tả. Selected evidence và candidate criterion của seed là proxy cho tải tiềm năng. Lượt live có thống kê work unit và payload riêng.

| Nhóm | Case | Trang | Section paths | Chunks | Criterion resolved | Criterion có witness runtime | Contract chars | Legal chars | Ngoại lệ |
|---|---|---:|---:|---:|---:|---:|---:|---:|---:|
| Small | CA360_322 | 21 | 38 | 52 | 129 | 127 | 435.751 | 128.706 | 1 |
| Small | CA360_001 | 79 | 56 | 133 | 129 | 128 | 736.614 | 128.706 | 1 |
| Small | CA360_056 | 52 | 53 | 108 | 26 | 40 | 207.806 | 26.730 | 0 |
| Medium | CA360_212 | 42 | 58 | 98 | 134 | 131 | 634.436 | 131.763 | 1 |
| Medium | CA360_035 | 50 | 32 | 87 | 132 | 374 | 1.803.609 | 234.051 | 1 |
| Medium | CA360_297 | 62 | 56 | 121 | 134 | 134 | 702.885 | 131.763 | 1 |
| Large | CA360_142 | 43 | 44 | 92 | 157 | 152 | 893.174 | 214.485 | 1 |
| Large | CA360_156 | 45 | 45 | 88 | 157 | 153 | 742.703 | 214.485 | 1 |
| Large | CA360_236 | 56 | 51 | 111 | 157 | 154 | 862.169 | 214.485 | 1 |

Contract chars cộng theo các liên kết selected FINAL seed và có thể đếm lại cùng chunk. Các cột C05 và C06 lấy từ hai truy vấn khác nhau trong seed nên số criterion có witness có thể lớn hơn số phiên bản resolved. PDF nào thuộc Gold DEV được xác nhận bằng index của archive Master có SHA-256 `bef754251299d71deccc8903e3c048fa76619ce2ebe9de96ad98466495530c7c`. Cả 9 PDF khớp đúng bytes và nguồn local. C01 Gold của cả 9 ghi `DRAFT_REVIEW` và `document_set_complete=true`. [Cách chọn](../scripts/select_llm_workloads.py), [chọn mẫu và SHA](../data/private/llm_workload_profile/selection-gold.json)

## Năng lực RTX 3070 Ti

Windows, driver NVIDIA 591.86, RTX 3070 Ti 8.192 MiB dedicated, RAM 31,82 GiB. Tải tổng hợp dùng đúng model và API với prompt thực tế lớn bằng 87% context, hai lần mỗi profile, prefix khác nhau và `prompt_eval_cached_count=0`. Mỗi lần sinh tối đa 256 token. Đây là phép đo dung lượng và tốc độ, còn các prompt C02/C07/C11 cấu trúc thật được báo riêng bên dưới.

| KV | Context | Prompt token × 2 | VRAM đỉnh / rảnh thấp nhất MiB | RAM rảnh thấp nhất MiB | Shared WDDM đỉnh MiB | Prompt tok/s | Sinh tok/s | Giây cold / warm |
|---|---:|---:|---:|---:|---:|---:|---:|---:|
| f16 | 16.384 | 14.289 | 5.244 / 2.774 | 19.770 | — | 4.765–4.864 | 103,5–106,3 | 7,38 / 4,02 |
| f16 | 32.768 | 28.539 | 5.680 / 2.338 | 19.369 | — | 4.256–4.308 | 95,6–95,7 | 12,77 / 8,77 |
| f16 | 65.536 | 57.049 | 6.739 / 1.279 | 18.402 | — | 3.575–3.637 | 80,8–81,3 | 21,95 / 18,06 |
| q8_0 | 16.384 | 14.289 | 5.048 / 2.970 | 19.858 | 712 | 4.687–4.776 | 21,2–103,5 | 13,41 / 4,06 |
| q8_0 | 32.768 | 28.539 | 5.316 / 2.702 | 19.693 | 692 | 4.169–4.214 | 91,3–91,9 | 12,97 / 9,05 |
| q8_0 | 65.536 | 57.049 | 6.028 / 1.990 | 18.914 | 727 | 3.514–3.533 | 74,7–75,9 | 22,27 / 18,59 |

Lúc model chưa nạp, VRAM dùng 912 MiB ở suite f16 và 909 MiB ở suite Q8_0. Shared WDDM là chỉ số toàn adapter từ PDH, bao gồm các tiến trình desktop. Suite f16 đầu chạy trước khi bật sampler PDH. Ollama báo `size_vram == size`, runner báo 33/33 layers trên GPU và xác nhận Flash Attention bật trên cả hai. Log Q8_0 xác nhận K/V dùng q8_0 với 544 MiB cache ở 32K và 1.088 MiB ở 64K. Cả 12 lượt HTTP 200 và `stop`, 0 OOM và 0 timeout. Tăng context làm reload model ở lượt đầu của mỗi profile. Q8_0 giảm đỉnh dedicated gần 364 MiB ở 32K và 711 MiB ở 64K trong các lượt đo này. Chênh lệch cold/warm lớn ở Q8_0 16K nên dùng kết quả warm khi bàn về throughput ổn định.

Suite f16 bổ sung bật PDH sau khi chấm Gold. Ba lượt 16K, 32K và 64K đều `stop`, với shared WDDM đỉnh lần lượt **682, 661 và 694 MiB**. Dedicated đỉnh là 5.138, 5.572 và 6.631 MiB, trên baseline desktop 802 MiB của suite này. Mức shared toàn adapter còn phụ thuộc hoạt động hệ thống. [Raw f16 có PDH](../data/private/llm_workload_profile/hardware-f16-pdh.jsonl)

**Context chọn cho workload là 32K f16, concurrency 1.** 64K chạy được trong hai phép thử gần đầy trên desktop hiện tại. Biên VRAM thấp hơn và adapter C07 hiện chặn cấu hình trên 32K. Phép đo 64K dùng output ngắn. Muốn nâng giới hạn triển khai cần lặp lại workload dài có structured output và nhu cầu output lớn trong điều kiện VRAM đại diện. [Runner phần cứng](../scripts/profile_ollama_hardware.py), [raw f16](../data/private/llm_workload_profile/hardware-f16.jsonl), [raw Q8_0](../data/private/llm_workload_profile/hardware-q8.jsonl), [log Q8_0](../data/private/llm_workload_profile/ollama-q8.log)

## Baseline 16K và phân loại lỗi

Baseline gần nhất lưu ở `pilot_dev_322` với C07 16.384/2.048, batch cap 3, 36 criterion analyses, trần 36.000 ký tự, full review bật. Trong 826,406 giây ca này có 22 lượt C07 `/api/chat`, 21 lượt semantic và 1 repair. 17 lượt dừng do `length`, 1 response thiếu tín hiệu `stop` hoặc `length`, 4 lượt transport `SUCCESS`. Lượt lớn nhất Ollama báo 14.938 input token lấy từ tất cả phản hồi. 94 tiêu chí C07 chạm `CALL_LIMIT`, 31 mang lỗi `INCOMPLETE_RESPONSE` sau khi batch fan-out, 4 tiêu chí có model provenance và finding `UNKNOWN`. C02 có 2 lượt HTTP thành công, C11 có 10 lượt, 5 cá nhân hóa và 5 output dừng do `length`. Trong 144 khuyến nghị C11, 134 giữ template do ngân sách.

`HD360_001` là baseline cũ với trần 80.000 ký tự, 20 criterion analyses, batch cap 3 và output 3.000. Backend phân loại 7 HTTP 400 thành `CONNECTION_ERROR`. Pilot này có 112 `CALL_LIMIT`. Probe tổng hợp cùng runtime xác nhận prompt vượt context có HTTP 400, còn giới hạn output sinh `done_reason=length`. Với log cũ, nguyên nhân chi tiết của từng HTTP 400 chỉ có thể suy ra. Con số 518 `CONTEXT_LIMIT` do đầu bài cung cấp thuộc bằng chứng lịch sử, chưa có run artifact tương ứng để tái tính trong thư mục này. Hai pilot lưu cục bộ cho các phân phối baseline độc lập. [Pilot 322](../data/private/benchmark_r14/pilot_dev_322/runtime-summary.json), [pilot 001](../data/private/benchmark_r14/pilot_dev_001/runtime-summary.json), [probe lỗi](../data/private/benchmark_r14/preparation/synthetic-limits.jsonl)

## Profiling pipeline, phân phối token và replay

Harness chạy route upload, create case, run, results và reports của ứng dụng qua TestClient trong tiến trình riêng, với HTTP Ollama thật. Scope audit bọc adapter của ba stage và liên kết request với X02 bằng `x02_call_id`. JSONL giữ IDs, digest, token, timing, JSON/schema validity, failure class và work unit outcome. `system_chars` đo phần chỉ thị, `workload_chars` đo phần payload. `estimated_input_tokens_chars_div3` là heuristic thô. Token thực lấy từ Ollama. Provider không trả counter thinking riêng cho các request đo được, nên log giữ `null` cho token thinking và đếm riêng ký tự trường thinking.

Guard của harness giới hạn lượt thử theo loại call, dự trữ token theo `num_ctx + num_predict` và kiểm tra deadline trước mỗi lượt. Timeout adapter giới hạn thời gian chờ từng request. `PROFILING_GUARD` là lý do riêng cho workload bị bỏ qua bởi phép đo. Kết quả hợp lệ đi qua validator và reasoner gốc. Logs metadata không chứa prompt hay văn bản trả lời. File prediction/report riêng trong `data/private` chứa nội dung nghiệp vụ của ca. [Trace](../scripts/llm_profile_trace.py), [harness](../scripts/profile_llm_workload.py), [replay](../scripts/profile_c07_checkpoint.py)

### Runtime DEV, 32K và batch cap 2 ở C07

Chín ca `FULL_ASSESSMENT` hoàn tất đến C13. C07 dùng `num_predict=4096`, `max_context_chars=55000`, criterion cap 160. C02 giữ 4K/512 và C11 chạy 4K/1.024. Guard cho một physical chat theo stage và loại call trên mỗi ca, với reserve tối đa 210.000 token và admission deadline 420 giây. C07 chưa hoàn tất JSON ở cả 9 lượt primary. C02/C11 đều hoàn tất các mẫu được gửi. Thống kê dùng percentile nội suy, đầu vào tính trên các lượt có `prompt_eval_count` và đầu ra chỉ tính các lượt `done=true`, `stop`.

| Stage và loại token | n | Min | Mean | p50 | p90 | p95 | Max |
|---|---:|---:|---:|---:|---:|---:|---:|
| C02 input | 2 | 666 | 773 | 773 | 858,6 | 869,3 | 880 |
| C02 output hoàn chỉnh | 2 | 10 | 83 | 83 | 141,4 | 148,7 | 156 |
| C07 input | 9 | 15.505 | 17.152,89 | 17.316 | 18.217,4 | 18.314,2 | 18.411 |
| C07 output hoàn chỉnh | 0 | — | — | — | — | — | — |
| C11 input | 9 | 1.786 | 1.878,78 | 1.840 | 1.980,8 | 1.982,4 | 1.984 |
| C11 output hoàn chỉnh | 9 | 390 | 477,89 | 440 | 574,6 | 577,8 | 581 |

C07 chiếm 9/20 chat nhưng có input trung bình cao nhất và mỗi primary mất trung bình 48,76 giây trong lượt này. C07 có 5.015 ký tự chỉ thị batch chung, với payload p50 41.632 ký tự. C02 tương ứng 939 và 1.296. C11 tương ứng 2.508 và 3.651. Các số ký tự phân tách overhead và workload ở cùng serializer. Token tổng còn bao gồm chat template. 32K đủ cho các prompt thực đo trong nhóm này, gồm cả 4.096 token đã sinh. Tương quan Pearson trên 9 C07 primary là **r=0,647** với contract evidence chars và **r=0,111** với legal evidence chars. Chỉ thay đổi tải theo PDF nên hai hệ số này là mô tả mẫu. Chưa thể ước lượng complexity→output hoàn chỉnh từ 9 giá trị censored. [Raw Runtime DEV](../data/private/llm_workload_profile/cohort/requests.jsonl), [thống kê Runtime DEV](../data/private/llm_workload_profile/runtime-summary.json)

Probe offline trên checkpoint CA360_322 tái hiện **32 `CONTEXT_LIMIT`** khi hạ gate xuống 17.000 ký tự, với 134 criterion trong checklist. Cùng checkpoint có 0 `CONTEXT_LIMIT` ở 36.000 và 55.000 ký tự. Probe này chỉ chạy gate backend, khác với HTTP 400 khi Ollama từ chối context và khác `OUTPUT_TRUNCATED` khi sinh chưa xong. [Probe gate](../data/private/llm_workload_profile/context-guard-probe.json)

### Replay C07 có đối chiếu đầu vào

Fork checkpoint live CA360_322 và giữ nguyên C02, selected FINAL C06, source verifier và knowledge pin. Chọn tám criterion đủ điều kiện với payload nhỏ nhất trong checkpoint theo serializer stock, giữ thứ tự của workflow. Batch 1, 2, 4 và 8 dùng prefix tương ứng của cùng nhóm. Giữ nguyên hai criterion và input 9.345 token khi thử ba output cap. Mỗi cấu hình gửi một primary và dùng schema, quote checks, adverse check và reasoner gốc. Trần ký tự 116.000 của phép thử cho phép kiểm tra phản hồi của Ollama đối với batch 8 nguyên vẹn.

| Batch thực | `num_predict` | HTTP | Input token | Eval token | Outcome | Giây |
|---:|---:|---:|---:|---:|---|---:|
| 1 | 2.048 | 200 | 5.483 | 422 | `stop`, JSON/schema hợp lệ, evidence check đi qua và finding `UNKNOWN` | 9,69 |
| 2 | 2.048 | 200 | 9.345 | 2.048 | Censored, cả 2 work units `INCOMPLETE_RESPONSE` | 21,38 |
| 2 | 4.096 | 200 | 9.345 | 4.096 | Censored, cả 2 work units `INCOMPLETE_RESPONSE` | 37,81 |
| 2 | 8.192 | 200 | 9.345 | 8.192 | Censored, cả 2 work units `INCOMPLETE_RESPONSE` | 75,53 |
| 4 | 8.192 | 200 | 18.120 | 8.192 | Censored, cả 4 work units `INCOMPLETE_RESPONSE` | 83,55 |
| 8 | 8.192 | 400 | — | — | Provider context limit, 92.549 ký tự payload chung | 0,14 |

Với batch 2, 9.345 input + 8.192 output vẫn nằm trong cửa sổ 32K. Tăng output cap làm tăng thời gian mà schema vẫn không hoàn tất. Phản hồi 8.192 token có 13.364 ký tự và không có dấu hiệu chỉ lặp whitespace ở cuối. Điều này xác định bottleneck là hoàn tất structured generation cho nhóm đã đo. Nguyên nhân model sinh dài trong từng trường chưa được quy kết. Batch 8 gặp một bottleneck khác ở input. Kết quả này cho phép ưu tiên batch 1 ở 32K. Để định lượng chênh lệch legal accuracy theo batch cần so cùng criterion trên Gold intake đã pin, với nhiều response vượt validator ở các cấu hình so sánh. [Replay plan](../data/private/llm_workload_profile/sweep/replay-plan.json), [raw sweep](../data/private/llm_workload_profile/sweep/requests.jsonl), [kết quả criterion](../data/private/llm_workload_profile/sweep/replay-summary.json)

### Gold DEV, 32K và batch 1 ở C07 semantic

Chạy theo đúng C01 `DRAFT_REVIEW` của cả 9 ca, `num_predict=4096` cho C07 và 1.024 cho C11. Full review có schema ma trận riêng, vì vậy batch cap 1 chỉ áp dụng cho semantic primary. Trong 36 chat, 36 hoàn tất `stop`. 0 chat có `done_reason=length`. Mọi percentile dưới đây mô tả mẫu đã đo và chỉ dùng output hoàn chỉnh.

| Stage và loại token | n | Min | Mean | p50 | p90 | p95 | Max |
|---|---:|---:|---:|---:|---:|---:|---:|
| C02 input | 2 | 665 | 772 | 772 | 857,6 | 868,3 | 879 |
| C02 output hoàn chỉnh | 2 | 10 | 82 | 82 | 139,6 | 146,8 | 154 |
| C07 input | 25 | 1.686 | 8.699,2 | 8.565 | 15.689,8 | 17.033,4 | 17.172 |
| C07 output hoàn chỉnh | 25 | 62 | 709,72 | 851 | 1.097 | 1.161,8 | 1.406 |
| C11 input | 9 | 1.802 | 1.888,11 | 1.840 | 2.006 | 2.042 | 2.078 |
| C11 output hoàn chỉnh | 9 | 400 | 479,89 | 463 | 588,4 | 617,2 | 646 |
| C07 `document_review` input | 9 | 6.461 | 11.177,78 | 8.565 | 17.096,8 | 17.134,4 | 17.172 |
| C07 `document_review` output hoàn chỉnh | 9 | 851 | 994,22 | 1.004 | 1.065 | 1.097 | 1.129 |
| C07 `micro_nlg` input | 7 | 1.686 | 1.982,71 | 1.762 | 2.359 | 2.410 | 2.461 |
| C07 `micro_nlg` output hoàn chỉnh | 7 | 62 | 101,43 | 110 | 120,4 | 122,2 | 124 |
| C07 `primary` input | 9 | 8.020 | 11.444,56 | 11.384 | 13.426 | 13.684 | 13.942 |
| C07 `primary` output hoàn chỉnh | 9 | 666 | 898,33 | 804 | 1.217,2 | 1.311,6 | 1.406 |

C07 có 9 full-review tiles gửi thật và 9 tile hoàn tất đúng schema. Phép đo giữ quota riêng cho nhánh này. Một tile hợp lệ chưa đủ xác nhận full-document coverage. Workflow ghi 0 artifact hoàn tất toàn ma trận. C07 ghi 7 micro-NLG, 0 adverse recheck và 0 lượt repair. Khi không xuất hiện adverse recheck, guard deterministic của đường này vẫn là một phần của audit. [Raw Gold DEV](../data/private/llm_workload_profile/gold-dev-v2/requests.jsonl), [phân phối và correlation](../data/private/llm_workload_profile/profile-summary.json)

Chín C07 primary đều qua JSON Schema. **5/9** proposal có observation qua kiểm tra evidence, còn 2 `UNREGISTERED_EXTERNAL_ID` và 2 `FOREIGN_QUOTE_ID` bị từ chối. C02 trả hai response đúng schema và không có đề xuất nào được merge thành fact trong mẫu này. Thời gian nạp model do Ollama báo cộng 75,29 giây trong 429,72 giây tổng thời gian case ở Gold DEV. Raw JSONL và X02 trong PostgreSQL khớp toàn bộ 20 lượt chat Runtime và 36 lượt chat Gold theo call ID, trace, input hash và digest.

## Call budget

Ở 9 ca `FULL_ASSESSMENT`, có 716 logical call intents, 20 physical chat và 696 intents bị guard phép đo giữ lại. Trong 716 intents, C02 có 4, C07 có 568, C11 có 144. Có 13 phản hồi lookup digest `/api/tags` và 33 lần thử HTTP quan sát được nếu cộng chat và lookup. Số C07 `CALL_LIMIT` và `CONTEXT_LIMIT` đều bằng 0 trong nhóm này. Phần còn lại của C11 vượt 16 khuyến nghị đã được budget nghiệp vụ phân loại. C07 không có HTTP repair trong nhóm này vì `INCOMPLETE_RESPONSE` ở native semantic batch không thuộc tập lỗi được sửa. Bảng sau ghi từng ca, gồm primary at adapter boundary theo dạng **dự định/thực hiện**, và C11 **APPLIED/fallback** kể cả `SKIPPED_BUDGET`.

| Case | Giây | Criterion C07 có package | C02 primary | C07 primary | C11 primary | C11 khuyến nghị | C11 áp dụng / giữ mẫu | Tổng HTTP |
|---|---:|---:|---:|---:|---:|---:|---:|---:|
| CA360_001 | 68,5 | 134 | 0/0 | 67/1 | 16/1 | 134 | 1/133 | 3 |
| CA360_035 | 87,8 | 132 | 0/0 | 60/1 | 16/1 | 136 | 1/135 | 3 |
| CA360_056 | 64,0 | 26 | 0/0 | 13/1 | 16/1 | 37 | 1/36 | 3 |
| CA360_142 | 73,3 | 157 | 2/1 | 77/1 | 16/1 | 157 | 1/156 | 5 |
| CA360_156 | 65,9 | 157 | 0/0 | 77/1 | 16/1 | 162 | 1/161 | 3 |
| CA360_212 | 70,0 | 134 | 0/0 | 65/1 | 16/1 | 138 | 1/137 | 3 |
| CA360_236 | 68,9 | 157 | 0/0 | 77/1 | 16/1 | 165 | 1/164 | 3 |
| CA360_297 | 147,3 | 134 | 0/0 | 67/1 | 16/1 | 137 | 1/136 | 4 |
| CA360_322 | 68,1 | 134 | 2/1 | 65/1 | 16/1 | 144 | 1/143 | 6 |

CA360_035 dùng đồng hồ stage của backend do timeout khi đọc results sau khi C13 đã commit. Receipt được khôi phục từ cùng run và không phát sinh lượt inference mới. Việc phát hiện thêm một lookup ở một số ca là hoạt động lấy digest, có số đo riêng trong JSONL. Khối bài toán full review, retry và held work ở Gold DEV được trình bày theo các mã riêng bên dưới.

### Phân bổ theo ca Gold DEV

Có 892 logical intents, 36 chat, 856 intents bị guard và 11 lookup digest. Mọi HTTP quan sát cộng lại là 47. C07 có 0 `CALL_LIMIT` và 0 `CONTEXT_LIMIT`. C11 áp dụng 9/829 khuyến nghị, giữ nguyên template cho 820, gồm 685 do budget nghiệp vụ. Full-review tile intents trong bảng là số workflow sinh trước khi gặp guard. Đây là cận dưới cho toàn ma trận của ca. Số `C07 ngoài transport` là công việc semantic mà observation provider ghi `PROFILING_GUARD`, `CONTEXT_LIMIT`, `CALL_LIMIT` hoặc `NO_SELECTED_C06`.

| Case | C02 cửa sổ đủ điều kiện | C02 primary dự định/thực hiện | C07 semantic dự định/thực hiện | Tile review thấy/đã gửi | C07 ngoài transport | C11 khuyến nghị | C11 primary dự định/thực hiện | C11 áp dụng/giữ mẫu | Tổng HTTP |
|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|
| CA360_001 | 0 | 0/0 | 81/1 | 2/1 | 80 | 81 | 16/1 | 1/80 | 5 |
| CA360_035 | 0 | 0/0 | 74/1 | 2/1 | 78 | 105 | 16/1 | 1/104 | 4 |
| CA360_056 | 0 | 0/0 | 14/1 | 2/1 | 13 | 29 | 16/1 | 1/28 | 4 |
| CA360_142 | 26 | 2/1 | 100/1 | 2/1 | 102 | 111 | 16/1 | 1/110 | 6 |
| CA360_156 | 0 | 0/0 | 100/1 | 2/1 | 102 | 115 | 16/1 | 1/114 | 5 |
| CA360_212 | 0 | 0/0 | 82/1 | 2/1 | 81 | 90 | 16/1 | 1/89 | 5 |
| CA360_236 | 0 | 0/0 | 102/1 | 2/1 | 102 | 118 | 16/1 | 1/117 | 5 |
| CA360_297 | 0 | 0/0 | 81/1 | 2/1 | 80 | 89 | 16/1 | 1/88 | 5 |
| CA360_322 | 16 | 2/1 | 81/1 | 2/1 | 81 | 91 | 16/1 | 1/90 | 8 |

[JSON tổng hợp theo từng PDF](../data/private/llm_workload_profile/profile-summary.json)

Để lập ngân sách cho một run, trước hết đếm các work unit đủ điều kiện sau rule extraction và scope/C06, rồi pack bằng đúng payload serializer. Với C07 thêm chi phí ma trận nhóm chunk × nhóm criterion cho full review khi đủ điều kiện. Với C11 số khuyến nghị và giới hạn payload có thể tính sau C10. Tách số work unit dự định xử lý, số batch chính đã pack, số chat phát ra và số thao tác fallback. Trong code baseline, `CALL_LIMIT` có thể xảy ra dù số chat nhỏ hơn trần criterion, vì một chat chứa nhiều tiêu chí. Full review chia sẻ ngân sách này và có thể rút phần còn lại của semantic. Ngân sách sửa lỗi phải ghi theo nguyên nhân và trừ theo HTTP thật ở tầng run. X02 và raw requests là hai điểm đối chiếu; lookup digest có thống kê riêng.

Ứng viên công thức là `primary = C02_windows + C07_primary_batches + C07_review_tiles + C11_eligible_recommendations`. Tính giới hạn stage từ số việc đã pack, tốc độ đo được, token dự kiến và deadline từng stage, rồi dùng thêm giới hạn cứng toàn run. `retry reserve` nên dựa trên tần suất lỗi có thể phục hồi và chi phí của đúng hành động phục hồi, chẳng hạn một repair cho lỗi alias hoặc một re-pack cho payload vượt context. Nếu reserve thiếu, lưu lý do và giữ deterministic fallback. Các lượt length-censored chỉ cho cận dưới. Cần chạy các batch độc lập đủ nhiều để chọn phân vị dự trữ theo stage. Một `max_calls` toàn cục đếm mọi criterion cùng cách sẽ tiếp tục trộn lẫn nhiều loại tải.

## Chất lượng trên Gold DEV

Trước khi đọc nhãn DEV, harness lưu SHA-256 của các prediction, report và receipt. Scorer R14 được gọi offline trên view chỉ chứa 9 ca DEV được chọn và witness của đúng các ca đó. Coverage release và adjudication được bảo toàn. File metrics là điểm của **pipeline có guard lấy mẫu**. Dự đoán `UNKNOWN` và thiếu lượt LLM do guard xuất hiện trong đúng phạm vi chấm. Các điểm sau không đại diện cho 360 hợp đồng hay chênh lệch pháp lý giữa hai batch.

| Chỉ số | Kết quả |
|---|---:|
| C02 KNOWN scalar có mapping | 75/77 |
| C05 scope | 1677/2907 |
| C05 applicability/version | 2822/2907 |
| C06 strict witness Recall@5 | 985/2813 |
| C07 ASSESSED đúng nhãn | 194/767 |
| C08 ASSESSED đúng status | 137/503 |
| C09 đúng status trên tổng occurrence Gold | 23/410 |
| C06 query hit@5 | 441/767 |
| C06 MRR@5 trên 767 query | 0,4943 |
| C07 Macro-F1 | 0,1223 |
| C09 ghép exact quote/trang | 43/410 |
| C13 `initial_draft` | 9/9 |
| C13 `source_hash` | 9/9 |
| C13 `knowledge_hash` | 9/9 |
| C13 `recommendation_risk_links` | 9/9 |
| C13 `reports_bound_to_run` | 9/9 |

| C07 Gold label | Đúng | Sai | Mẫu Gold |
|---|---:|---:|---:|
| SATISFIED | 41 | 482 | 523 |
| VIOLATED | 0 | 43 | 43 |
| MISSING | 0 | 30 | 30 |
| UNKNOWN | 153 | 18 | 171 |

C11 có 9 kết quả cá nhân hóa qua validator. Scorer R14 chưa chấm chất lượng nội dung C11. [JSON điểm](../data/private/llm_workload_profile/gold-dev-metrics.json), [manifest dự đoán](../data/private/llm_workload_profile/gold-dev-v2/1-4096/prediction-manifest.json), [log scorer](../data/private/llm_workload_profile/gold-dev-v2-scorer.log)

## Cấu hình ứng viên và phạm vi triển khai

| Stage | Static baseline đề xuất | Căn cứ và giới hạn |
|---|---|---|
| C02 | 4K/512, mỗi lần một cửa sổ, giữ 2 cửa sổ mặc định | Output hoàn chỉnh Gold max 154 token. Mẫu ít nên giữ cap hiện tại. |
| C07 | 32K f16, batch semantic 1, `num_predict=4096`, timeout/request 150 giây, char gate 55.000 | Max output C07 sống trong Gold là 1406 token qua các loại call. Replay batch 1 hoàn tất ở 2.048. Có thể thử 2.048 cho semantic riêng. Cấu hình hiện tại dùng chung cap với ma trận full review. Giữ cap 4.096 cho static baseline có full review. |
| C11 | 4K/1.024, một khuyến nghị mỗi lượt, giữ guard payload hiện hữu | 3/9 mẫu Gold dùng nhiều hơn 512 token, max 646. 512 đã cắt output ở pilot cũ. |

Trần tĩnh của C02 là cả mức tối thiểu và tối đa đã chọn cho profile đầu. C11 cũng dùng 1.024 tĩnh. Với C07, nếu tách semantic khỏi full review ở bước sau, khoảng thử nghiệm theo các mẫu hiện có là 2.048–4.096. 8.192 là safety cap của adapter cho thí nghiệm có căn cứ, vì tăng cap đến mức đó trong batch 2 đã không giải quyết được completion. Giữ token/input margins và retry reserve dưới dạng cấu hình khi có thêm số liệu. Chưa nên huấn luyện bộ ước lượng output hoặc nâng context theo số trang. 150 giây là timeout đã dùng ở C07 trong profiler. C02/C11 giữ timeout adapter 240 giây ở baseline. Thông lượng structured generation và chi phí reload giữa 4K và 32K cần được đưa vào deadline, vì throughput tổng hợp không bao gồm toàn bộ overhead của từng stage.

1. Giữ static theo triển khai gồm model digest, quantization Q4_K_M, concurrency 1, KV f16, context 32K cho C07 và runtime 4K cho C02/C11. Pin deadline và timeout hữu hạn. Để kiểm soát tải, giữ stage routes, schema validators, coverage gates và Gold adjudication độc lập với các điều chỉnh về ngân sách.
2. Đo token theo tokenizer của model và template thực. Khi tính `max_input = num_ctx - reserved_output - system/template overhead - safety_margin`, dùng residual giữa estimate và actual theo loại prompt để chọn margin. Giữ nguyên cả phần evidence quyết định, ngoại lệ và mâu thuẫn khi chia batch. Tin cậy token actual của request hoàn tất và ghi rõ các lần bị kiểm tra chặn.
3. C07 có lý do thực nghiệm để thử pack theo kích thước payload và số criterion. Giữ C02 theo cửa sổ và C11 theo từng khuyến nghị. Chỉ dùng output estimator khi kiểm định train/validation trên các cấu hình có đủ completion và đối chiếu Gold cho thấy lợi ích so với profile tĩnh.
4. Ưu tiên thử schema có cardinality chính xác cho batch semantic rồi đo lại. Validator cuối đã yêu cầu đúng một proposal cho mỗi alias, còn schema hiện tại để array `proposals` mở. Dùng cùng annotation và work units để kiểm tra liệu ràng buộc lúc sinh có giảm output censored, giữ quote binding và cải thiện completion so với batch 1.
5. Thêm chính sách run budget và recovery reserve sau khi số liệu thu được ổn định qua các họ tài liệu. Kiểm thử resume idempotent, full-review matrix completeness và riêng dữ liệu đã adjudicate. Chạy so sánh matched trên DEV/VALIDATION với cùng Gold labels và C01. Dùng TEST cho phép đo đã khóa theo quy trình benchmark riêng.

## Tệp và lệnh tái lập

- Thư mục thí nghiệm `data/private/llm_workload_profile/` chứa archive pin, lựa chọn DEV, JSONL, C13, receipt, log và các kết quả scorer. [Thư mục](../data/private/llm_workload_profile/)
- `python -m scripts.profile_ollama_hardware --cache-label f16 --output <hardware.jsonl>` chạy 16K, 32K và 64K trên Windows. Với Q8_0 khởi động Ollama loopback bằng `OLLAMA_FLASH_ATTENTION=1`, `OLLAMA_KV_CACHE_TYPE=q8_0`, `OLLAMA_NUM_PARALLEL=1`, chạy cùng runner với URL và nhãn cache thực tế.
- `python -m scripts.select_llm_workloads --runtime <runtime-root> --output <selection.json>` tạo inventory. `--gold <extracted-dev-input-root>` áp dụng nếu có thư mục input Gold DEV tách riêng. Lựa chọn đã đo có pin C01 từ archive tại `selection-gold.json`.
- `python -m scripts.profile_llm_workload --selection <selection-gold.json> --output <new-dir> --variant 1:4096` chạy từ PDF đến C13. Dùng Python của `.venv` và database benchmark đã seed. `--resume` đọc lại run đang có khi lỗi ở bước nhận báo cáo và giữ kết quả đã hoàn tất.
- `python -m scripts.profile_c07_checkpoint --selection <selection.json> --checkpoint <case-dir> --output <new-dir> --max-context-chars 116000` chạy đối chiếu batch và output cap. Trần ký tự này chỉ dùng cho sweep đo tải.
- `python -m scripts.score_llm_profile_dev --gold-archive <master.zip> --selection <selection-gold.json> --run <gold-dev-dir> --gold-dev-view <new-dev-view> --metrics <metrics.json>` khóa dự đoán rồi dùng scorer R14 offline.
- `python -m scripts.summarize_llm_workloads --runs <cohort-dir> <sweep-dir> <gold-dev-dir> --output <profile-summary.json>` xuất phân phối và workload theo PDF.
- Kiểm tra hồi quy `175 passed` cho unit tests C07 observations, full-document review và recommendations. Ruff và kiểm tra cú pháp Python đều đạt cho các script profiling.
