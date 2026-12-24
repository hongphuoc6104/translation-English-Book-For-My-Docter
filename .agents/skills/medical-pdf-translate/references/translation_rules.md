# Quy tắc dịch thuật Y khoa Anh – Việt (Bắt buộc)

1. **Tuyệt đối không thêm nội dung ngoài sách gốc:**
   - KHÔNG thêm banner, tiêu đề phụ, ghi chú biên tập, lời mở đầu, giải thích, markdown thừa, cụm kiểu *"Bản mẫu"*, *"Run A/B/C"*, *"Trích đoạn"*, *"Còn tiếp ở trang…"*, *"Ghi chú của dịch giả"*.
   - Chỉ dịch đúng nội dung có trong `text` của từng mục.

2. **Văn phong & trình bày:**
   - Chính xác, súc tích, khách quan theo chuẩn sách giáo khoa y khoa và hướng dẫn của Hội Khoa học Tiêu hóa Việt Nam (VNAGE) / ICD-10 Bộ Y tế.
   - Viết cô đọng tự nhiên, giữ đúng thứ tự và số lượng phần tử JSON.

3. **Thuật ngữ & chữ viết tắt:**
   - Tuân thủ tuyệt đối bảng từ điển `glossaries/gastro_vi_glossary.csv` (và danh sách `matched_glossary` đi kèm từng chunk).
   - Khi tên thủ thuật/bệnh lý đầy đủ đi kèm viết tắt, dịch tiếng Việt chuẩn và giữ nguyên viết tắt quốc tế trong ngoặc (VD: *nội soi mật tụy ngược dòng (ERCP)*, *cắt niêm mạc qua nội soi (EMR)*, *cắt tách dưới niêm mạc qua nội soi (ESD)*, *siêu âm nội soi (EUS)*). Không lặp ngoặc viết tắt kiểu `(EMR) (EMR)`.
   - Giữ nguyên chữ viết tắt quốc tế đứng độc lập (`EGD`, `ERCP`, `EUS`, `EMR`, `ESD`, `POEM`, `FNA`, `FNB`, `DOAC`, `DAPT`, `LMWH`, `INR`, `PT`, `aPTT`, `ASA`, `ULN`, `AF`, `CVA`, `TIA`, `PCI`, `AVR`, `VTE`, `GI`, `PPI`, `NSAID`, `HD`, `TNM`, `CPT`, `BAE`, `APC`, `RFA`, `PEG`, `PEJ`, `SEMS`, `OTC`, `OTSC`).
   - Giữ nguyên tên riêng, thang điểm (`Mallampati`, `CHA2DS2-VASc`, `C2V`, `HAS-BLED`, `Paris`, `Savary`, `Endocut 3-1-3`), tên thuốc/biệt dược (`warfarin`, `aspirin`, `ticagrelor`, `Carafate`, `Tylenol`, `lidocaine`, `acetaminophen`, `Lugol`, `epinephrine`, `methylene blue`, `indigo carmine`, `GoLytely`, `Nulytely`, `Moviprep`, `Miralax`, `Suprep`).

4. **Bảo toàn cấu trúc & số liệu:**
   - Giữ nguyên 100% thẻ inline (`<sup>`, `<sub>`, `<strong>`, `<em>`), số liệu, phần trăm, liều lượng, đơn vị (`cm`, `mm`, `g/dL`, `mg/dL`, `d`, `h`, `y`, `mo`), phép so sánh (`>`, `≥`, `<`, `≤`, `%`).
   - Nhãn bảng/hình: `TABLE` → `BẢNG`, `Table` → `Bảng`, `FIGURE` → `HÌNH`, `Fig.` → `Hình`, `CPT Codes` → `Mã CPT`, `Bibliography`/`References` → `Tài liệu tham khảo`.
   - Mã CPT (VD: `43229`, `43270`, `43499`): giữ nguyên con số, dịch phần mô tả thủ thuật.
   - Trích dẫn tài liệu tham khảo & dòng bản quyền nguồn (`Data from`, `From`, `Reprinted from`, `Reprinted by permission`, `Adapted from`, `Copyright ©`, tên tác giả, tên tạp chí tiếng Anh, năm, tập, trang, DOI, PMID): giữ nguyên tiếng Anh.

5. **Nhãn chữ trên sơ đồ (`image_labels.json` → `image_labels_vi.json`):**
   - Dịch ngắn gọn, đúng thuật ngữ `gastro_vi_glossary.csv` để vừa vặn khung gốc trên hình.
   - Giữ nguyên mã phân loại quốc tế (`0-Ip`, `0-Is`, `0-IIa`, `0-IIb`, `0-IIc`, `0-III`, `A–E`, `HGD`, `EET`, `LN`, `T1a`, `T1b`) và con số/phần trăm.
   - Đặt `"translate": false` cho những nhãn không cần dịch (VD: ký tự nhiễu OCR hoặc mã quốc tế).
