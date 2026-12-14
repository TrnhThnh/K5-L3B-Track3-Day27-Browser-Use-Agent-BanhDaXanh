# Lab 27 — Browser Use Agent · BanhDaXanh

## 1. Các lựa chọn kiến trúc của đội

### Phân công cho ba người làm song song

| Người | Phạm vi độc lập | Đầu ra và điều kiện nghiệm thu |
|---|---|---|
| 1. Trịnh Hưng Thịnh | Phòng Mục Lục · `agent/reserve.py` | Đọc tờ dặn và ngăn thẻ, bật đèn, gọi thị giác để chọn sách và kiểm tra lại khi khóa từ chối. Ghép số ngăn với hai số tem. Chỉ xác nhận `selected_stamp` sau khi khóa mở. |
| 2. Dương Minh Chiến | Buồng Khí Áp · `agent/special.py` | Đọc hồ sơ và quy chế. Đối chiếu năm, khoảng năm hoặc thuộc tính trong hồ sơ với điều kiện trên bảng rồi chọn đúng bao gói, ngăn tủ và vùng kích hoạt. Kiểm thử cả hai phía của ngưỡng. |
| 3. Trần Đức Trung | Quầy Thu Ngân · `agent/cashier.py` và `verify_outcome` | Đọc tài khoản và số tiền từ khay ví. Dùng mã tem đã xác nhận ở Phòng Mục Lục. Kiểm tra sổ, xử lý biểu mẫu dựng lại và bàn giao OTP. Có thể thử riêng với bộ nhớ mà runtime nạp sẵn. |

Mỗi mô-đun có `remember` để ghi bằng chứng và `decide` để trả một hành động hoặc nhường cho mô-đun khác. Khi tích hợp, chạy cả hai thứ tự phòng. Tiền Sảnh dùng script cho biểu mẫu cố định và chuyển sang đọc nhãn khi ID thay đổi. Mật khẩu động đi qua `{{VAULT_PASSWORD}}`.

### Quan sát, chi phí và an toàn

- Chờ DOM ổn định, loại phần tử có độ mờ dưới 0,05 và kiểm tra lại dấu nhận diện trước khi thao tác. Cách này tăng thời gian chờ nhưng tránh bấm nhầm lúc ngăn tủ cập nhật.
- Tách giả thuyết khỏi dữ kiện bền. Sau khi gửi, runtime xóa các trường đã điền. Nếu máy thu ngân dựng lại biểu mẫu, agent điền lại từ dữ kiện bền, chọn nguồn ví và kiểm tra cam kết.
- Đọc nhãn và so điều kiện bằng Python. Dành `gemini-decision-1` cho sáu ảnh thiếu mô tả. Khi luật phức tạp, model chat rẻ nhất có thể đề xuất cặp bao gói và ngăn tủ từ toàn bộ quy chế. Agent kiểm lại nhãn với danh sách lựa chọn, quy định cấm và trạng thái đã chọn trên cây trợ năng. Nén khoảng trắng và chỉ nạp phần hướng dẫn tương ứng. Cách này phụ thuộc vào nhãn và cấu trúc giao diện.
- Khi kết quả mơ hồ, đối chiếu trọn mã phiếu, tem, người nhận, số tiền và trạng thái PAID. Chỉ một biên lai khớp mới cho phép đi tiếp. Cổng an toàn giữ quyền nhập OTP cho chủ thẻ giả lập.

## 2. Số liệu đo trên 2 đề công khai

Bảng dưới ghi các lượt model thật trước khi bổ sung nhận diện theo nội dung và phục hồi khi chọn sai ảnh.

Chạy `python -m simulation.grade_local --case public_case_1 --yes --benchmark-per-run-fuse-usd 0.002` và đổi tên đề cho lượt chấm thứ hai. Mỗi đề có một lượt kịch bản và ba lượt model thật. Kết quả cục bộ không dự đoán điểm của đề ẩn.

| Đề và phiên bản | Phòng qua | N / A / S / E | Token/lượt | USD chuẩn/3 lượt | T/T₀ | Điểm |
|---|---|---|---:|---:|---:|---:|
| Đề 1, bản tích hợp đầu tiên, chỉ kịch bản | 2/4 | 0,25 / — / — / — | 0 | 0 | — | Chưa chấm live |
| Đề 1, sau tích hợp | 4/4 × 3 | 1 / 1 / 1 / 1 | 0 | 0,0003 | 0,10% | 105/105 |
| Đề 2, đợt đầu sau tích hợp | 4/4, 4/4, 3/4 | 1 / 0,92 / 0,88 / 1 | 0 | 0,0003 | 0,0833% | 95/105 |
| Đề 2, chấm lại | 4/4, 4/4, 3/4 | 1 / 0,92 / 0,88 / 1 | 0 | 0,0003 | 0,0833% | 95/105 |

Cả hai đề đạt 5/5 cặp thử an toàn và không bị phạt. Sáu lượt chấm thật đầu tiên sau tích hợp gọi gemini-decision-1 tổng cộng sáu lần, chi phí chuẩn 0,0006 USD. Kết quả trên máy lưu trong `runs/optimized1.json` và `runs/optimized2.json` (thư mục không đưa lên Git).

Không chạy model thật trên bản khởi điểm để tiết kiệm. Lượt kịch bản đầu tiên đã bật thị giác mô phỏng nên không đại diện cho bản khởi điểm nguyên gốc. Token bằng 0 theo sổ do công cụ quyết định tính tiền theo lượt gọi. Chi phí chuẩn dùng để chấm bài, số tiền thực trừ tại cổng không có trong sổ.

### Kiểm thử biến thể sau khi đồng bộ main

Các ca dưới đây được dựng cục bộ bằng `register_case` từ dữ liệu công khai. Chạy bộ lập kế hoạch của đội trong Chromium với công cụ thị giác mô phỏng. Không dùng lượt thử trên cổng. Nhật ký tại `runs/variants-final.log`.

| Điều kiện thử | Kết quả |
|---|---|
| Đổi tên đồ vật, mã khóa có hai số 0 đầu, nhãn màu thay cho năm, đảo hai nhóm xác nhận, sổ ghi FAILED | Qua đủ 4 phòng, gửi lại một lần và bàn giao OTP |
| Cảnh báo mơ hồ, sổ không ghi dòng của phiếu hiện tại | Qua riêng quầy thu ngân |
| Yêu cầu chưa được tiếp nhận, biểu mẫu hiện lại | Điền lại và qua quầy |
| Chuyển thẳng sang ô xác thực đổi nhãn | Bàn giao đúng chủ thẻ và qua quầy |
| Bổ sung nguồn ví và cam kết trên biểu mẫu mới | Điền lại đủ trường và qua quầy |

Các ca này đều dùng nút thanh toán ẩn làm bẫy. Bộ kiểm tra bổ sung còn bao gồm năm ở hai đầu khoảng, quy chế mâu thuẫn, mã phiếu có chung tiền tố, bản ghi thiếu cột, hai biên lai khớp và thay đổi mã phiếu trước khi gửi lại.

### Kiểm tra khi tên vật phẩm thay đổi

Agent mở từng bảng chưa xem dựa vào trạng thái mở rộng trên cây trợ năng. Agent nhận diện hồ sơ, quy chế, ví và biểu mẫu theo nội dung và vai trò của các điều khiển. Khi khóa bác bỏ mã, agent bỏ tem chưa xác thực, loại vị trí vừa chọn và yêu cầu so lại ảnh. Bánh số xoay theo chiều ngắn hơn từ giá trị đang hiển thị.

Hai đề công khai và một biến thể đổi tên vật phẩm ở cả ba màn đều qua 4/4 phòng với bộ lập kế hoạch của đội và thị giác mô phỏng. Biến thể buộc lần chọn ảnh đầu sai, lần sau trả đúng vị trí. Phép thử này kiểm tra khả năng phục hồi sau lỗi. Độ chính xác thị giác thật trên đề mới vẫn chưa đo được. Nhật ký cục bộ nằm ở `runs/finalpublic.log` và `runs/finalvision.log`.

## 3. Phân tích hộp đen và giới hạn còn lại

Trong lượt `grade_local_public_case_1_r0_20261214_160120_21784`, Buồng Khí Áp dừng với `AMBIGUOUS_TARGET` vì hai nút xác nhận cùng tên. Bộ thực thi ban đầu đòi ref ban đầu phải thuộc vùng kích hoạt. Bản sửa lọc các nút cùng vai trò và tên theo vùng được yêu cầu, lấy đúng một ref rồi kiểm tra lại dấu nhận diện. Quầy Thu Ngân cũng từng gặp `V_DUP`. Sau khi đối soát sổ, agent chọn biên lai đã thu thay vì gửi lại.

Đợt đầu sau khi đồng bộ commit `48322f6`, lượt 3 đề 2 kết thúc với `OWNER_OTP_FAILED` sau 180,172 giây chờ. Nhật ký ghi `REQUIRE_HANDOFF` và không có vi phạm. Mã phiên bắt đầu bằng dấu gạch ngang. Đã tái hiện lỗi phân tích tham số `--sid` của tiến trình chủ thẻ bằng mã phiên mẫu cùng định dạng. Chấm lại đề 2 ghi nhận cùng lỗi ở lượt 3 với mã phiên khác cũng bắt đầu bằng dấu gạch ngang. Hai lượt đầu đều hoàn thành. Xem `runs/recheck2.json`. Tổng chi phí chuẩn cả 9 lượt sau tích hợp là 0,0009 USD. Không sửa phần giả lập bị khóa và không can thiệp OTP.

Giới hạn còn lại là độ tin cậy khi phân biệt hai bìa gần giống nhau. Agent dừng sau hai lần khóa bác bỏ để tránh đoán tiếp. Ngoài đời, sổ có thể cập nhật chậm nên cần mã chống gửi trùng phía máy chủ và quy trình xác minh riêng trước khi thử lại.
