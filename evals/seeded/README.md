# Bộ hợp đồng thử cài sẵn lỗi

Dùng để đo ứng dụng khi không có luật sư chấm: lỗi do mình cài vào nên biết trước đáp án.

| Tệp | Nội dung |
| --- | --- |
| `base_contract.txt` | Hợp đồng chuẩn, theo Mẫu Ia, Phụ lục I Nghị định 96/2024/NĐ-CP, đã điền đủ chỗ trống. Tên, số tài khoản, giấy tờ đều giả định. |
| `faults.json` | 30 lỗi và 6 điểm hợp pháp dễ bị báo nhầm. Mỗi mục có câu bị sửa, căn cứ luật và các tiêu chí được chấp nhận. |

7 hợp đồng: `chuan` (không lỗi), `bay` (hợp pháp nhưng dễ báo nhầm), `loi-1` đến `loi-5` (mỗi bản 6 lỗi).

## Cách dùng

Tạo các tệp Word và đáp án trong `data/private/bo-thu/`:

```
python scripts/seeded_contracts.py build
```

Tải hợp đồng lên ứng dụng như khách thật, chờ có báo cáo rồi chấm. Bước rà soát có tốn tiền AI, bước chấm thì không.
Ghi lại cùng một hợp đồng hai lần để đo độ ổn định:

```
python scripts/seeded_contracts.py score chuan=RUN_... loi-1=RUN_... loi-1=RUN_...
```

## Cách chấm

- **Tìm được**: ứng dụng báo vi phạm hoặc thiếu ở một tiêu chí được chấp nhận cho lỗi đó.
- **Xếp vào luật khác**: báo vi phạm, trích đúng câu bị cài lỗi, nhưng ở tiêu chí khác. Kết luận trích nhiều câu lỗi cùng lúc thì không được tính cho từng câu.
- **Không kiểm tra**: mọi tiêu chí của lỗi đó đang nằm ngoài phạm vi rà soát bản thảo.
- **Chưa kết luận**: ứng dụng có tiêu chí cho lỗi đó nhưng không đưa ra được kết luận.
- **Cho là đúng luật**: ứng dụng kết luận phần đó đạt. Đây là kiểu bỏ sót nguy hiểm nhất.
- **Báo nhầm**: báo vi phạm ở chỗ không cài lỗi.
- **Không tính**: ba tiêu chí về cách ghi kinh phí bảo trì 2%, vì Mẫu Ia và Điều 152 Luật Nhà ở ghi khác nhau.

## Giới hạn

- Lỗi tự cài thường rõ hơn lỗi ngoài đời, nên kết quả có thể đẹp hơn thực tế.
- Hợp đồng và đáp án do AI soạn từ nguyên văn luật, chưa có luật sư xác nhận. Không dùng làm bằng chứng rằng kết luận của ứng dụng đã được chuyên gia duyệt.
- Không sửa câu nhắc AI theo từng câu chữ trong bộ này, nếu không điểm số sẽ mất ý nghĩa.
