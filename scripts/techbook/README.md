# techbook: dịch sách kỹ thuật Anh – Việt

Dùng cho sách AI, NLP, lập trình, DevOps. Sách y khoa vẫn dùng skill `medical-pdf-translate`.

Nguyên tắc: đoạn văn được tách và dịch; công thức, hình, bảng phức tạp cắt nguyên từ PDF gốc nên không mất nội dung. Sản phẩm nằm trong `jobs/techbook/<id>/` (git-ignored, có bản quyền, không công bố).

| Bước | Lệnh (`P=.venv/bin/python`) |
|---|---|
| Hồ sơ sách | `scripts/techbook/books/<id>.json`, PDF gốc ở `jobs/techbook/<id>/source.pdf` |
| Mục lục chương từ PDF | `$P scripts/techbook/chapters.py <id>` |
| Tách | `$P scripts/techbook/extract.py <id>` rồi `lint.py <id>` |
| Dịch bằng agy | `$P scripts/techbook/translate.py <id>` (tự chờ khi quota 5 giờ còn 5%) |
| Dịch bằng Codex | thêm `--model codex:low:gpt-5.6-luna` (cần soát lại toàn bộ) |
| Dịch bằng sub agent | `sub.py pack <id> 45000 20`, agent `techbook-translator`, `sub.py import <id> keep` |
| Bảng dạng ảnh | `tables.py list <id>`, agent làm theo `tables.md`, `check_tables.py <id>` |
| Soát song ngữ | `review.py pack <id> <tên> <trang đầu> <trang cuối>`, agent làm theo `review.md`, `review.py apply <id>` |
| Quét lỗi | `scan.py <id>`, `audit.py <id>` |
| Dựng PDF | `$P scripts/techbook/build.py <id>` |
| EPUB | `epub.py extract <id>`, dịch, `epub.py build <id>` |

Chất lượng đo ngày 2026-12-25 (tỷ lệ mục phải sửa khi soát): Claude Sonnet sub agent khoảng 0,2%; `gemini-4-hydrogen-medium` khoảng 5%; Codex `gpt-5.6-luna` khoảng 13%, có lẫn chữ nước khác.
