# Phạm vi Quy ước Đánh giá 1-PDF, Hạn chế Hiện tại & Hướng Phát triển

> Tài liệu tóm tắt quy ước nghiệp vụ cho phiên bản rà soát **1 tệp PDF đơn lẻ** (`CONTRACT_AT_CONCLUSION` / Gold R15 baseline), đồng thời ghi nhận các hạn chế hiện hữu và lộ trình nâng cấp tiếp theo để phục vụ trình bày slide và cập nhật backlog kỹ thuật.

---

## 1. Phạm vi & Quy ước Hệ thống khi Rà soát trên 1 File PDF Duy nhất

Ở phiên bản hiện tại, toàn bộ pipeline đánh giá tuân thủ (`C01`–`C13`) và bộ chuẩn đối chiếu `Gold R15` hoạt động theo 4 quy ước cốt lõi sau:

1. **Phạm vi đánh giá (`CONTRACT_AT_CONCLUSION` — Đơn tài liệu):**
   - Hệ thống rà soát bản dự thảo hợp đồng mua bán căn hộ tại thời điểm giao kết, **chỉ căn cứ duy nhất trên bằng chứng văn bản xuất hiện trong 1 tệp PDF đầu vào** (`document_set_complete = False`).
   - Không giả định hoặc tự điền thông tin từ các giấy tờ rời bên ngoài bộ hồ sơ chưa được cung cấp.

2. **Nguyên tắc an toàn không suy diễn (*Fail-Closed / Grounded Reasoning*):**
   - Mọi yêu cầu pháp lý phụ thuộc dữ kiện ngoài hợp đồng — ví dụ:
     - Dữ kiện chuyển tiếp áp dụng luật đối với hợp đồng ký từ `01/08/2024` (dự án có Thông báo đủ điều kiện bán nhà ở hình thành trong tương lai trước `01/08/2024` hay chưa),
     - Bảo lãnh ngân hàng, Giấy phép xây dựng, Giấy chứng nhận quyền sử dụng đất (`GCN QSDĐ`), hoặc Phụ lục thanh toán/vật liệu tách rời không nằm trong PDF chính
     — đều được giữ ở trạng thái **`UNKNOWN`** tại `C05`/`C07` và tổng hợp thành **`INSUFFICIENT`** tại `C08`, kèm lý do thiếu chứng cứ tường minh.
   - Hệ thống **tuyệt đối không đoán bừa `COMPLIANT` hay `VIOLATED`** khi thiếu bằng chứng trực tiếp trong văn bản; quyền xác minh cuối cùng đối với các điểm thiếu chứng từ được chuyển cho luật sư/người rà soát.

3. **Xử lý dự thảo còn ô trống điền tay (`[●]`, `....`):**
   - Phân biệt rõ giữa **thiếu thông tin cần hoàn thiện trước khi ký** (placeholder trong bản mẫu hợp đồng) với **điều khoản vi phạm điều cấm của pháp luật**.
   - Các ô trống hợp lệ trên bản dự thảo mẫu được đánh dấu để bổ sung/xác nhận thay vì kết luận oan là vi phạm.

4. **Phạm vi kiểm định trích dẫn pháp luật (`C09`):**
   - Chỉ kết luận trạng thái hiệu lực (`VALID` / `STALE` / `INVALID`) đối với **văn bản quy phạm pháp luật (VBQPPL)** được định danh rõ ràng trong Kho tri thức, đồng thời phát cảnh báo ở cấp Điều/Khoản khi văn bản có quan hệ sửa đổi/bãi bỏ một phần (`AMENDED_ARTICLE`, `REPEALED_ARTICLE`, `PARTIALLY_AMENDED_DOCUMENT`).
   - Các giấy tờ hành chính/pháp lý cá biệt của dự án (Công văn, Giấy phép, GCN...) hoặc tên luật ghi chung không rõ năm ban hành/số hiệu được giữ ở trạng thái **`UNKNOWN`** để tránh chọn nhầm phiên bản văn bản pháp luật.

---

## 2. Hạn chế Hiện tại & Hướng Phát triển (Limitations & Future Work)

Các điểm dưới đây được chủ động tách khỏi phạm vi `1-PDF` / `Gold R15` hiện tại để đảm bảo tính công bằng khi benchmark và tập trung vào năng lực lõi của mô hình, đồng thời làm danh sách nâng cấp cho các giai đoạn tiếp theo:

1. **Hồ sơ đa tài liệu & Dữ kiện chuyển tiếp (`CaseDocument` / `transition_facts`):**
   - *Hạn chế:* Giao dịch bất động sản thực tế thường đi kèm nhiều tệp rời (Hợp đồng chính, Phụ lục tiến độ thanh toán, Phụ lục danh mục vật liệu, Thông báo đủ điều kiện bán, Thư bảo lãnh ngân hàng...). Khi chỉ nhận 1 tệp PDF đơn lẻ và chưa có trường nhập dữ kiện chuyển tiếp ngoài hợp đồng, các hợp đồng ký từ `01/08/2024` trở đi sẽ có nhiều yêu cầu dừng ở `UNKNOWN` / `INSUFFICIENT`.
   - *Lý do chưa gộp vào luồng benchmark hiện tại:* Bổ sung `transition_facts` và hồ sơ phụ lục rời sẽ làm thay đổi giả định đầu vào so với `Gold R15`, dẫn tới lệch kết quả đối chiếu nếu chưa xây dựng bộ dữ liệu + đáp án mở rộng tương ứng.
   - *Hướng phát triển:*
     - Mở rộng API và giao diện tải lên đa PDF theo vai trò tài liệu (`MAIN_CONTRACT`, `ANNEX`, `ELIGIBILITY_NOTICE`, `BANK_GUARANTEE`) gắn vào `external_evidence_registry`.
     - Bổ sung luồng nhập dữ kiện chuyển tiếp có xác nhận của người rà soát (`human_verified`) kèm chứng từ tham chiếu và cho phép chạy lại `C05`–`C08`.
     - Bổ sung ingestion/chunking liên-tài-liệu và xây dựng bộ mẫu phụ lục + benchmark mở rộng (`Gold R16+`) để nghiệm thu đầy đủ luồng đa hồ sơ.

2. **Độ chính xác nhận diện vi phạm (`C07`) ở chế độ Zero-shot & Tối ưu chi phí định tuyến:**
   - *Hạn chế:* Các mô hình LLM zero-shot đã tiệm cận trần hiệu năng đối với các tình huống suy luận ranh giới `SATISFIED ↔ UNKNOWN` và phát hiện vi phạm tinh vi (`VIOLATED Recall`). Đồng thời tỷ lệ đẩy lên Tier-2 escalation còn cao.
   - *Hướng phát triển:* Thực hiện fine-tune SFT/QLoRA trên tập huấn luyện chuyên biệt cho `C07` để bứt phá `W-F1`, `Macro-F1` và `VIOLATED Recall`; sau đó tinh chỉnh ngưỡng trigger Tier-2 để giảm chi phí token khi vận hành.

3. **Mở rộng độ phủ trích dẫn `C03`/`C09` & Hiệu chỉnh `C05`:**
   - *Hạn chế:* Một số quy chuẩn kỹ thuật và trích dẫn thực tế (`TCVN`/`QCVN`, `Quy chế quản lý, sử dụng nhà chung cư`, trích dẫn rút gọn nối tiếp `"Điều X khoản Y"`) còn bị bỏ sót ở bước tách span `C03`; đồng thời cần tiếp tục rà các trường hợp `C05` chuyển trạng thái quá tự tin (`UNKNOWN → CONFIRMED`).
   - *Hướng phát triển:* Tách thành các bản cập nhật độc lập hoàn toàn deterministic: bổ sung pattern nhận diện VBQPPL/quy chuẩn còn thiếu cho `C03`/`C09` và hiệu chỉnh rule `C05` trên tập `DEV`.

4. **So sánh nhiều vòng đàm phán (Redline / Diff `Draft v1 → Draft v2`):**
   - *Hạn chế:* Pipeline hiện đánh giá độc lập từng bản dự thảo, chưa liên kết các phiên bản sửa đổi trong cùng một hồ sơ.
   - *Hướng phát triển:* Bổ sung cơ chế liên kết phiên bản dự thảo và báo cáo đối chiếu trực tiếp: lỗi nào ở `v1` đã được khắc phục, lỗi nào còn tồn đọng và lỗi nào mới phát sinh ở `v2`.

5. **Hoàn thiện triển khai thực tế (Production Hardening):**
   - *Hạn chế & Hướng phát triển:*
     - **Bảo mật dữ liệu (PII Redaction):** Che ẩn thông tin cá nhân nhạy cảm (CCCD, số tài khoản, địa chỉ...) trước khi gửi nội dung sang Cloud LLM.
     - **Xác thực & Cô lập multi-tenant:** Rà soát và siết cấu hình `AUTH_MODE` mặc định cho môi trường production.
     - **Chất lượng OCR & Đầu ra cho luật sư:** Nâng cấp xử lý bảng biểu 2D/PDF scan chất lượng thấp và hỗ trợ xuất báo cáo `.docx` có chú thích trực tiếp (`Comment` / `Track Changes`).
