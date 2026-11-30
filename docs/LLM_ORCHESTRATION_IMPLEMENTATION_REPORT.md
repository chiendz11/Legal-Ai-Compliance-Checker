# Shared LLM orchestration cho Legal AI Compliance Checker

## Cấu hình triển khai

Profile opt-in `qwen35_4b_f16` dùng `qwen3.5:4b-q4_K_M` trên Ollama. C07 dùng 32.768 token context, output cap 4.096, timeout 150 giây và character guard 55.000. C02 và C11 giữ context 4.096, lần lượt cấp tối đa 512 và 1.024 token output. C02 giữ tối đa hai window được policy hiện hành chọn. C07 semantic dùng batch một tiêu chí. Full-document review giữ cấu trúc tile. C11 cá nhân hóa từng khuyến nghị đủ điều kiện sau khi sinh khuyến nghị deterministic.

| Thành phần | Context | Output cap | Đơn vị công việc |
|---|---:|---:|---|
| C02 semantic | 4.096 | 512 | Window đủ điều kiện |
| C07 semantic | 32.768 | 4.096 | Tiêu chí đủ điều kiện, có C06 FINAL hoặc đường bằng chứng độc lập đã xác minh |
| C07 full review | 32.768 | 4.096 | Tile nhóm chunk × nhóm tiêu chí |
| C07 adverse, micro-NLG và repair | 32.768 | 4.096 | Work unit của nhánh hiện hành |
| C11 personalization | 4.096 | 1.024 | Một khuyến nghị |

Benchmark sử dụng Windows, RTX 3070 Ti 8.192 MiB, RAM 31,82 GiB, Ollama 0.40.17, Flash Attention, KV F16 và một inference slot. Source baseline là `c3aea11689724d4ce34cebd5bda7d74d68fdbc5b`, knowledge snapshot là `4ab2d7ea296ea908e25c09fcb6d5f073f1ebe1917678b36390f803b1c725804a` và model digest là `d8b0f5e9760cd1682034f292d7ef72ec46f432149be0df7574bf2d6e92e38c04`. [Báo cáo profiling và hardware](LLM_WORKLOAD_PROFILING_REPORT.md)

## Điều phối và kiểm soát bằng chứng

- `shared/llm/orchestration.py` quản lý deployment profile, tokenizer, preflight, ngân sách run và từng loại call, khóa concurrency trong process và metrics. Ba adapter Ollama dùng chung admission và ghi telemetry cạnh X02. Settings nạp policy, service wiring kiểm tra provider và batch size, workflow runner mở phạm vi ngân sách theo attempt.
- C02 lập danh sách sau rule extraction. C07 lập kế hoạch semantic sau scope, profile, version và evidence gates. Full review tính tiles và cells trước khi gửi, ghi covered cells và chỉ đăng ký artifact khi ma trận đạt coverage gate. C11 lập kế hoạch từ danh sách ứng viên cá nhân hóa.
- Full review, semantic primary, adverse recheck, micro-NLG, recovery, C02 và C11 có ngân sách hữu hạn riêng. Primary admission trong workload mode bị giới hạn bởi số request dự kiến. Repair hoặc split dùng recovery reserve. C11 có tùy chọn nhận phần còn dư sau các stage bắt buộc. Hai nhánh pilot tắt tùy chọn này.
- Khi admission thành công, budget giữ chỗ cho toàn bộ context của request rồi tính token theo usage provider. Nếu usage thiếu, budget tính toàn bộ context. Kế hoạch, cache, `/api/tags`, X02, request, acceptance và fallback có bộ đếm riêng. Các adapter gửi `truncate=false` và `shift=false` khi policy hoạt động.
- Token preflight kiểm tra toàn bộ chat frame, quota output, schema allowance và margin. Character guard, token preflight, lỗi context do Ollama và output bị cắt được ghi riêng. Với review tile có thể chia theo đường xử lý hiện có, mọi tile con vẫn phải qua gate và dùng recovery reserve. Semantic batch một giữ nguyên tiêu chí và bằng chứng. Khi kết nối thất bại trước lúc gửi request, workload mode có thể đợi 250 ms và thử lại một lần bằng recovery reserve. X02 ghi hai attempt với số thứ tự riêng. Khi đã gửi request và gặp read timeout, Ollama có thể còn generation. Request đó được tính vào ngân sách và workflow dùng fallback. Các parser và validator của C02, C07 và C11 tiếp tục quyết định kết quả nghiệp vụ.
- Sau workflow restart, runner bảo thủ và vô hiệu hóa inference trong attempt tiếp theo để tránh phát lại request chưa biết đã chạy hay chưa. Cơ chế này vẫn cho phép deterministic fallback và C13. Restart giữ granularity hiện tại của workflow. Hash chống lặp request trong cùng attempt và log admission chứa ID, checksum và bộ đếm. Mặc định không ghi nội dung PDF hay prompt.

## Hiệu chỉnh tokenizer và chi phí đổi context

Tokenizer Qwen được pin bằng SHA-256 `5f9e4d4901a92b997e463c1f46055088b6cca5ca61a6522d1b9f64c4bb81cb42`. Tokenizer đếm system và user message đã serialize cùng delimiters và assistant prefix của Qwen. Schema native đi qua trường `format`, nên phần dự phòng schema được ghi tách khỏi token prompt dùng để đối chiếu với `prompt_eval_count`. Margin 32 là cấu hình bảo thủ ban đầu. Dữ liệu residual trong pilot dùng để kiểm tra lại giá trị này.

| Probe native có structured output | Chat frame ước lượng | Prompt token thực | Actual − estimate |
|---|---:|---:|---:|
| 4K | 1.955 | 1.954 | −1 |
| 32K | 9.155 | 9.154 | −1 |

Trong bảy lượt probe, chuyển từ 4K sang 32K hoặc ngược lại tốn 3,657–3,693 giây cho `load_duration`. Lượt warm cùng profile tốn khoảng 3,7–3,9 ms. So sánh throughput end-to-end với một profile chung 32K cần matched run riêng. Bench F16 trước đó ghi 5.680 MiB đỉnh ở 32K và 6.739 MiB ở 64K. Lượt 64K dùng workload synthetic nên profile triển khai giữ 32K.

Ở pilot HD360_001 trước đó, X02 lưu bảy lỗi C07 là `CONNECTION_ERROR` sau HTTP 400 và thiếu error body để xác nhận context overflow. Pilot HD360_322 sau đó dùng C07 16K/2.048. Có 17/22 request C07 trả HTTP 200 và kết thúc với `done_reason=length`. Profiling replay ghi lỗi context cụ thể ở batch tám. Các quan sát này dẫn đến việc đo riêng giới hạn context, output cap và giới hạn ký tự.

## Pilot DEV đối sánh

Ba ca được chọn theo workload inventory của profiling trước. CA360_056 đại diện small, CA360_212 đại diện medium và CA360_156 đại diện large. Hai nhánh cùng dùng PDF đã đối chiếu SHA, C01 và Gold DEV, snapshot, model, schema và context. Nhánh A dùng điều phối tĩnh với work-unit cap cũ được cấu hình đủ rộng và các hard caps chung. Nhánh B bật token preflight, plan theo workload và recovery theo loại lỗi. Cả hai chạy hết workload mà guardrail cho phép. Trace của profiling ở chế độ quan sát.

| Ngân sách một PDF | Physical call cap | Token cap | Giây |
|---|---:|---:|---:|
| C02 | 2 | 8.192 | 40 |
| C07 semantic | 160 | 2.900.000 | 1.440 |
| C07 full review | 110 | 2.100.000 | 1.280 |
| C07 adverse recheck | 20 | 220.000 | 180 |
| C07 micro-NLG | 20 | 130.000 | 100 |
| Recovery dùng chung | 16 | 400.000 | 220 |
| C11 | 16 | 65.536 | 240 |
| Toàn run | 344 | 5.823.730 | 3.620 deadline |

Đây là giới hạn của pilot, lấy từ workload inventory, tốc độ generation đã đo và cấu trúc tile hiện hành. Cột giây ở từng call kind chia thời gian inference. Deadline toàn run tính theo đồng hồ thực. Tiêu chí mở rộng sang chín PDF gồm cả ba cặp đến C13, accounting và pin khớp, full-review artifact hoàn chỉnh cho ca đủ điều kiện, workload thiết yếu nằm trong caps, và matched scorer không cho thấy suy giảm mà phải thay đổi gate hoặc khuyến nghị rollout.

Pilot C dùng checkpoint DEV với cùng work units, evidence và model digest cho các biến thể. Pilot C chỉ chạy sau khi cả ba run B đã đến C13, X02 đối soát được, và không có OOM, timeout hoặc lỗi pipeline ngăn phép thử. Bước này khảo sát exact-cardinality và output cap 2.048 ở batch một. Batch bốn chỉ là ứng viên sau khi batch hai đạt độ tin cậy và accepted observations/minute với cùng work units. [Runner replay DEV](../scripts/profile_c07_checkpoint.py)

Kết quả từng nhánh được xuất qua receipt PDF-to-C13, workload summaries, raw runtime JSONL, event ngân sách, X02 và mẫu VRAM. C13, completion của LLM, coverage ma trận và status pháp lý được đọc từ các trường riêng. Thư mục local được ignore trong Git là `data/private/llm_orchestration/paired-dev/`. [Launcher pilot](../scripts/run_orchestration_pilot.py) · [Gold DEV scorer](../scripts/score_llm_profile_dev.py)

Có thể tái lập pilot với database local `legal_checker_benchmark_r14`, Ollama đã pin và các file scope/policy đã lưu. Dùng thư mục output mới cho lần đo độc lập. `--resume` dùng cho lần chạy bị ngắt với cùng policy và selection.

```powershell
python -m scripts.run_orchestration_pilot --selection data/private/llm_orchestration/pilot-selection.json --static data/private/llm_orchestration/policy-static.json --workload data/private/llm_orchestration/policy-workload.json --output data/private/llm_orchestration/paired-dev-reproduction
python -m scripts.summarize_orchestration_pilot --pilot data/private/llm_orchestration/paired-dev-reproduction --output data/private/llm_orchestration/paired-dev-reproduction/comparison.json
```

### Cặp CA360_056

| Chỉ số | A static | B workload |
|---|---:|---:|
| Đến C13 | Có | Có |
| Inference chat · lookup metadata | 41 · 2 | 41 · 2 |
| Full review tiles · ô phủ | 22/22 · 242/242 | 22/22 · 242/242 |
| Semantic đã lập kế hoạch · trả proposal · được chấp nhận | 3 · 3 · 1 | 3 · 2 · 1 |
| C11 áp dụng · fallback về template | 16 · 2 | 16 · 2 |
| Prompt · output token | 203.764 · 27.222 | 203.174 · 30.588 |
| Pipeline, giây | 320,890 | 357,718 |
| Peak VRAM lấy mẫu, MiB | 5.589 | 5.595 |
| Accepted semantic observations/phút trên toàn run | 0,187 | 0,168 |

Mỗi nhánh có 41 record khớp giữa admission, trace HTTP và X02, với cùng input hash theo từng request và token usage khớp ở các lượt thành công. C07 residual là −1 token trên cả 50 lượt C07 ở hai nhánh. C11 residual là 0 trên 32 lượt. C02 không chọn window nào trên PDF này. B có một lượt semantic chạm trần output; các request còn lại kết thúc đúng schema. Hai lượt chạy riêng có runtime IDs riêng và có thể sinh output khác nhau. Chênh lệch thời gian của cặp này chưa tách được ảnh hưởng của chính sách khỏi biến thiên output.

R14 cho kết quả giống nhau ở cả hai nhánh. C02 đúng 9/9 trường được chấm. C05 khớp 173/323 scope và 306/323 applicability/version. C06 có 4/53 strict witness hits. C07 đúng 10/14 và Macro-F1 0,495. C08 đúng 9/13. C09 khớp 3/44 occurrences. Điểm C07 theo lớp cho thấy SATISFIED precision 0,75, recall 0,90, VIOLATED precision và recall bằng 0 trên ba nhãn, UNKNOWN precision 0,50 và recall 1,00. Mẫu này có 0 nhãn MISSING.

### Cặp CA360_212

| Chỉ số | A static | B workload |
|---|---:|---:|
| Đến C13 | Có | Có |
| Inference chat · lookup metadata | 170 · 2 | 169 · 2 |
| Full review tiles · ô phủ | 85/85 · 918/918 | 85/85 · 918/918 |
| Semantic đã lập kế hoạch · trả proposal · được chấp nhận | 68 · 67 · 42 | 68 · 67 · 37 |
| C11 áp dụng · fallback về template | 16 · 27 | 15 · 31 |
| Prompt · output token | 1.422.429 · 125.711 | 1.422.435 · 124.992 |
| Pipeline, giây | 1.560,438 | 1.531,875 |
| Peak VRAM lấy mẫu, MiB | 5.703 | 5.658 |
| Accepted semantic observations/phút trên toàn run | 1,615 | 1,449 |

X02 khớp toàn bộ 339 inference. Cả hai nhánh có một semantic response chạm trần output. B chặn một request C11 trước HTTP vì 3.234 token prompt ước lượng + 70 schema + 1.024 output + 32 margin = 4.360 trên context 4.096. C11 dùng template cho ca này. Số khuyến nghị deterministic đủ điều kiện khác nhau giữa hai run sau C07, nên chênh lệch số fallback còn phản ánh chênh lệch upstream.

Hai run end-to-end dùng cùng nguồn evidence và tái tạo các artifact C06 và full review theo từng run. C06 strict witness hits khác nhau giữa hai nhánh, nên các điểm đo chênh lệch toàn pipeline và chưa cô lập được ảnh hưởng của policy.

### Cặp CA360_156

| Chỉ số | A static | B workload |
|---|---:|---:|
| Đến C13 | Có | Có |
| Inference chat · lookup metadata | 227 · 2 | 227 · 2 |
| Full review tiles · ô phủ | 110/126 · 1.185/1.350 | 110/126 · 1.185/1.350 |
| Semantic đã lập kế hoạch · trả proposal · được chấp nhận | 100 · 96 · 29 | 100 · 98 · 31 |
| C11 áp dụng · fallback về template | 16 · 81 | 16 · 80 |
| Prompt · output token | 2.045.348 · 187.061 | 2.043.327 · 190.343 |
| Pipeline, giây | 2.278,984 | 2.296,578 |
| Peak VRAM lấy mẫu, MiB | 5.665 | 5.792 |
| Accepted semantic observations/phút trên toàn run | 0,763 | 0,810 |

Admission từ chối tile tiếp theo với `CALL_BUDGET_EXHAUSTED` ở cả hai run. Còn 165 ô và full-review artifact chưa đủ điều kiện đăng ký. Cả hai nhánh tiếp tục thực thi 100 semantic primary như đã lập kế hoạch. Full review sử dụng 1.121,003 giây ở A và 1.103,526 giây ở B, dưới giới hạn 1.280 giây. Trần gọi 110 lượt đã chặn phần còn lại. So với kế hoạch 126 tile, cần ít nhất 16 primary slots bổ sung cho PDF này, chưa tính thời gian và recovery của các tile còn lại.

### Tổng hợp ba cặp A/B

| Chỉ số | A static | B workload |
|---|---:|---:|
| Pipeline đến C13, report integrity đạt | 3/3 | 3/3 |
| Ma trận full review hoàn chỉnh | 2/3 | 2/3 |
| Logical chat intents · physical chat · metadata requests | 439 · 438 · 6 | 439 · 437 · 6 |
| Structured responses hoàn chỉnh, đúng JSON Schema | 433/438 | 433/437 |
| Semantic primary đã gửi · hoàn tất proposal · qua validator | 171 · 166 · 72 | 171 · 167 · 69 |
| Semantic output truncation | 5 | 4 |
| Accepted semantic observations/phút trên toàn run | 1,038 | 0,989 |
| C11 áp dụng · fallback về template | 48 · 110 | 47 · 113 |
| Prompt · output token | 3.671.541 · 339.994 | 3.668.936 · 345.923 |
| Tổng pipeline, giây | 4.160,312 | 4.186,171 |
| Peak VRAM lấy mẫu, MiB | 5.703 | 5.792 |

Cả 875 lượt inference khớp record X02 và trace HTTP. 776 lượt C07 semantic hoặc full review có residual −1 token, bốn lượt micro-NLG và 95 lượt C11 có residual 0. Prompt C07 thực tế lớn nhất là 17.118 token. Sáu run không ghi provider context error, OOM, timeout hoặc transport retry. Nhánh B ghi đúng một preflight rejection ở C11. C02 ưu tiên rule extraction và không chọn window nào trên ba PDF này. Preflight C02 và retry trước khi gửi request được kiểm chứng bằng transport mock. Dữ liệu live của pilot không có adverse recheck hoặc repair để đo throughput riêng cho hai nhánh đó.

Bốn full-review matrices hoàn chỉnh bao gồm cả small và medium ở mỗi nhánh. Hai ma trận của ca large còn thiếu do call cap. Gate mở rộng lên chín PDF vì vậy không đạt. Điều phối giữ opt-in để tiếp tục kiểm chứng. Kết quả này chưa hỗ trợ dùng policy cho Gold Master hoặc mở TEST.

### Điểm R14 trên ba PDF Gold DEV

| Chỉ số | A static | B workload |
|---|---:|---:|
| C02 trường scalar có nhãn | 28/29 | 28/29 |
| C05 scope | 519/969 | 519/969 |
| C05 applicability/version | 941/969 | 941/969 |
| C06 strict witness hits | 243/753 | 245/753 |
| C07 criteria assessed | 98/208 | 94/208 |
| C07 Macro-F1 | 0,2310 | 0,2218 |
| C08 assessed | 62/133 | 61/133 |
| C09 exact occurrences và trạng thái | 7/107 | 7/107 |

| C07 label | Support | A precision · recall | B precision · recall |
|---|---:|---:|---:|
| SATISFIED | 148 | 0,777 · 0,493 | 0,761 · 0,473 |
| VIOLATED | 9 | 0 · 0 | 0 · 0 |
| MISSING | 9 | 0 · 0 | 0 · 0 |
| UNKNOWN | 42 | 0,219 · 0,595 | 0,207 · 0,571 |

Cả sáu C13 có initial draft, source và knowledge hashes khớp, recommendation–risk links hợp lệ và report gắn đúng run. Tất cả vẫn ở `DRAFT/PENDING` và cần review. B đã chặn một request vượt quota dự trù, song độ chính xác C07 và accepted observations/phút thấp hơn trong mẫu ba ca này. Chênh lệch quan sát được chưa tách khỏi biến thiên trong phản hồi model, evidence do pipeline sinh lại và thời gian chạy trên cùng workstation. Chính sách giữ nguyên các gate evidence, scope và temporal khi đi đến kết luận cuối.

### Pilot C, exact-cardinality và output cap

Ba run B đã đến C13, qua đối soát X02 và đạt gate ổn định để chạy replay. Replay dùng bốn tiêu chí đủ điều kiện của CA360_322 trên checkpoint DEV khớp SHA và C01 Gold. Scope receipt gốc được kiểm tra và cấp lại cho run replay theo cùng C01. Các biến thể chia sẻ cùng work units, evidence đã chọn, model digest và context 32K. Replay giữ deterministic validation và tắt batch repair để đo primary generation. Cả 12 chat khớp ID và request hash với X02.

| C07 semantic | JSON hoàn chỉnh và đúng schema | Alias xác nhận | Observation qua kiểm tra | Output token | Giây inference | Accepted/phút inference | Gold C07 |
|---|---:|---:|---:|---:|---:|---:|---:|
| Batch 1 stock, 2.048 | 4/4 | Theo từng tiêu chí | 1/4 | 2.170 | 31,267 | 1,919 | 0/4 |
| Batch 1 stock, 4.096 | 4/4 | Theo từng tiêu chí | 1/4 | 2.170 | 22,343 | 2,685 | 0/4 |
| Batch 2 stock, 4.096 | 0/2 | 0/4 | 0/4 | 8.192 | 79,250 | 0 | 1/4 |
| Batch 2 exact-cardinality, 4.096 | 0/2 | 0/4 | 0/4 | 8.192 | 76,328 | 0 | 1/4 |

Hai batch 2 có prompt 10.645 và 11.319 token ở cả hai biến thể. Ollama trả HTTP 200 và cả bốn lượt chạm trần 4.096 output token trước khi hoàn tất JSON. Native schema nhận `minItems=maxItems=2`. Run này chưa xác nhận được mức Ollama thực thi keyword khi tạo đủ phần tử, do không có response hoàn chỉnh. Validator test tiếp tục từ chối alias trùng, thiếu hoặc ngoài batch. Điểm 1/4 của batch hai đến từ `UNKNOWN` fallback trùng một nhãn Gold. Batch hai không đạt gate completion hay accepted throughput, nên không chuyển sang batch bốn.

Batch một sinh cùng output token trên cả bốn tiêu chí ở hai cap. Output lớn nhất là 690 token. Ollama báo prompt cache gần toàn bộ ở lượt 4.096 chạy sau, nên chênh lệch latency của hai lượt chịu ảnh hưởng của cache. Deployment giữ output cap 4.096 vì có chín semantic response chạm trần này trong sáu run end-to-end, trong khi phép thử 2.048 chỉ có bốn work units. Chưa có căn cứ để bật adaptive output, adaptive batching hay dynamic context. [Runner replay DEV](../scripts/profile_c07_checkpoint.py)

### Quyết định về profile

Qwen 3.5 4B với C07 32K/4.096 xử lý được toàn bộ prompt C07 mà các ngân sách đã cho gửi trong pilot. Giới hạn đã chặn full review của ca large là số lượt gọi. Output truncation vẫn xuất hiện ở semantic batch một. C11 có một prompt 4K cần fallback khi tính đủ output, schema và margin. Dữ liệu này hỗ trợ giữ profile đo được 4K/32K/4K, batch một và chế độ opt-in cho DEV/VALIDATION. Để chọn cấu hình Gold Master, cần có ma trận hoàn chỉnh trong guardrails đại diện và điểm quality đã kiểm chứng trên VALIDATION.

## Kiểm thử

Toàn bộ suite backend với PostgreSQL cô lập ghi nhận 1.865 pass và 7 skip. Bảy skip gồm sáu reference replay cần private database và một PDF fixture dùng font LiberationSans theo đường dẫn Linux. Khi chạy bổ sung sáu reference replay trên CA360_056 và CA360_212 với database benchmark, kết quả là 2 pass và 4 fail. Worktree của commit baseline cho cùng kết quả trên hai ca này. Hai lỗi so sánh báo cáo C13 frozen và hai lỗi cấu hình source storage đã xuất hiện ở baseline. Các kiểm thử admission C02/C07 qua HTTPX mock, X02, phân loại output, giới hạn deadline, reserve riêng, retry kết nối hữu hạn và alias ownership đạt. Ruff, kiểm tra format, Python syntax và `git diff --check` đạt.

## Bật và rollback

1. Cài optional extra `orchestration` của backend. Đặt tokenizer đã xác minh checksum vào `data/private/llm_orchestration/qwen35-tokenizer.json`. Policy mẫu chứa ngân sách của pilot và có đường dẫn tokenizer tương đối. [Policy mẫu](../configs/llm_orchestration_qwen35_4b_f16.example.json)
2. Đặt `LLM_ORCHESTRATION_CONFIG=<đường-dẫn-policy.json>` để nạp policy và profile tương ứng. Nếu đặt cả `LLM_DEPLOYMENT_PROFILE`, tên profile phải khớp. Explicit adapter environment overrides có ưu tiên cao hơn profile. Kiểm tra lại các biến `C07_LLM_TIMEOUT_SECONDS`, `C07_LLM_MAX_OUTPUT_TOKENS`, `C11_OLLAMA_MODEL` và `C11_LLM_OUTPUT_TOKENS` nếu sao chép từ `.env.example`. Provider mode và flags nghiệp vụ vẫn do cấu hình hiện hành quyết định. Khi dùng policy này, mọi adapter LLM được bật phải dùng Ollama local. Cấu hình Ollama một inference slot, Flash Attention và KV F16. Với queue inline, lease cần bao phủ cả deadline inference và phần workflow ngoài inference. Worker Celery gia hạn lease khi chạy.
3. Có thể dùng `mode=static` để chạy đối chứng cùng hard caps. Để rollback admission và ngân sách shared, bỏ `LLM_ORCHESTRATION_CONFIG` và restart worker. Bỏ thêm `LLM_DEPLOYMENT_PROFILE` nếu muốn quay lại adapter defaults cũ. Không cần database migration.

Model, prompt và policy cần được khóa sau đánh giá DEV/VALIDATION trước khi dùng TEST. C11 tiếp tục được đánh giá qua acceptance của validator, tỷ lệ cá nhân hóa và template fallback vì R14 chưa chấm chất lượng nội dung khuyến nghị.
