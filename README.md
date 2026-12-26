# Dịch sách y khoa Anh – Việt bằng Claude Code Desktop

Đưa vào một file PDF sách y khoa tiếng Anh, nhận lại PDF tiếng Việt: giữ hình, bảng và tài liệu tham khảo; dịch cả chữ trong hình; có mục lục
và bookmark. Chỉ cần Claude Code Desktop, không cần phần mềm AI hay khóa API nào khác.

## Cài đặt trên Windows 10/11 (64-bit)

1. Cài **Claude Desktop** từ [claude.com/download](https://claude.com/download), đăng nhập tài khoản Claude trả phí (nên dùng gói Max cho sách dày).
2. Tải dự án: bấm **Code → Download ZIP** ở đầu trang này, giải nén vào `C:\medbooks`.
   Thư mục đúng là thư mục có file `setup.ps1` bên trong. Không đặt trong OneDrive.
3. Mở Claude Desktop, vào tab **Code**, chọn thư mục đó, rồi gửi câu:

   > Cài đặt dự án này theo hướng dẫn trong SETUP.md

4. Bấm cho phép khi Claude xin chạy lệnh. Nếu Windows hỏi quyền cài *Microsoft Visual C++*, chọn **Yes**.
5. Khi Claude báo `READY` là xong. Mở phiên mới trong cùng thư mục để bắt đầu dịch.

Muốn tự cài không qua Claude: bấm đúp `setup.cmd`.

## Dịch một cuốn sách

1. Chép file PDF vào thư mục `source_books`.
2. Gửi cho Claude: *"Dịch cuốn sách trong source_books sang tiếng Việt"*. Có thể yêu cầu một chương hoặc một khoảng trang.
3. Kết quả nằm ở `output\<tên sách>\<tên sách>.vi.pdf`.

- Để máy không ngủ và không tắt Claude trong lúc dịch.
- Hết hạn mức sử dụng thì Claude dừng. Khi có lại, gửi *"tiếp tục dịch"*: phần đã dịch được giữ nguyên.
- Đóng file PDF kết quả trước khi yêu cầu dựng lại.
- Bản dịch do AI tạo ra: đối chiếu bản gốc trước khi dùng liều thuốc và chỉ định vào lâm sàng.

## Bản quyền

Kho này chỉ chứa mã nguồn, từ điển thuật ngữ và cấu hình. PDF gốc, bản dịch và dữ liệu trung gian đã nằm trong `.gitignore`, không đưa lên GitHub.
Phông Noto và DejaVu, danh sách từ tiếng Anh đi kèm giấy phép trong `.claude/skills/medical-pdf-translate/resources/`.
